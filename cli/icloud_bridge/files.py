"""Bounded transfers between Drive tools and local files."""
import asyncio
import base64
import binascii
from contextlib import suppress
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile


CHUNK = 262144
LIMIT = 100 * 1024 * 1024
READ = "icloud_download_file_content"


class TransferError(RuntimeError):
    """Only fixed messages suitable for display."""


def _name(path):
    parts = path.split("/")
    if any(not p or p != p.strip() or p in (".", "..") or "\\" in p or "\0" in p
           for p in parts):
        raise TransferError("Invalid Drive path")
    return parts[-1]


def _require(valid):
    if not valid:
        raise TransferError("Invalid transfer response")


def _transfer_id(result):
    _require(isinstance(result, dict))
    value = result.get("transferId")
    _require(isinstance(value, str) and value)
    return value


async def _close(call, transfer_id):
    with suppress(Exception):
        await call("icloud_transfer_close", {"transferId": transfer_id})


async def _chunk(call, tool, args):
    for attempt in range(4):
        try:
            return await call(tool, args)
        except TimeoutError as exc:
            if attempt == 3:
                raise
            delay = getattr(exc, "retry_after", None)
            await asyncio.sleep(2 ** attempt if delay is None else delay)


def _decode(page, offset, size):
    _require(type(page.get("offset")) is int and page["offset"] == offset)
    content = page.get("content")
    _require(isinstance(content, str) and len(content) <= 4 * ((CHUNK + 2) // 3))
    try:
        data = base64.b64decode(content, validate=True)
    except (ValueError, binascii.Error):
        raise TransferError("Invalid file encoding") from None
    end = offset + len(data)
    _require(base64.b64encode(data).decode() == content)
    _require((data or size == 0) and len(data) <= CHUNK and end <= size)
    _require(type(page.get("nextOffset")) is int and page["nextOffset"] == end)
    _require(page.get("eof") is (end == size))
    return data


async def _receive(call, page, stream, metadata):
    digest = hashlib.sha256()
    size = metadata["size"]
    offset = 0
    while True:
        _require(isinstance(page, dict) and type(page.get("size")) is int)
        _require(all(page.get(k) == v for k, v in metadata.items()))
        data = _decode(page, offset, size)
        stream.write(data)
        digest.update(data)
        offset += len(data)
        if offset == size:
            break
        page = await _chunk(call, READ, dict(transferId=metadata["transferId"],
                                            offset=offset, length=CHUNK))
    if digest.hexdigest() != metadata["sha256"]:
        raise TransferError("File checksum mismatch")


async def download(call, path, to, overwrite=False) -> dict:
    name = _name(path)
    folder = Path(to)
    target = folder / name
    if not folder.is_dir():
        raise TransferError("Select an existing destination folder")
    page = await call(READ, dict(path=path, length=CHUNK))
    transfer_id = _transfer_id(page)
    try:
        size = page.get("size")
        _require(type(size) is int and 0 <= size <= LIMIT)
        sha = page.get("sha256")
        mime = page.get("mimeType")
        _require(isinstance(sha, str) and re.fullmatch("[a-f0-9]{64}", sha))
        _require(isinstance(mime, str) and mime)
        metadata = dict(name=name, size=size, sha256=sha, mimeType=mime,
                        transferId=transfer_id, encoding="base64")
        with tempfile.NamedTemporaryFile(dir=folder, delete_on_close=False) as stream:
            await _receive(call, page, stream, metadata)
            stream.close()
            try:
                if overwrite:
                    os.replace(stream.name, target)
                else:
                    os.link(stream.name, target)
            except FileExistsError:
                raise TransferError("Destination already exists") from None
        return dict(success=True, path=str(target), size=size)
    finally:
        await _close(call, transfer_id)


def _version(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _unchanged(source, stream, version):
    if (_version(os.fstat(stream.fileno())) != version or
            _version(source.lstat()) != version):
        raise TransferError("Source file changed")


def _open_source(path, flags):
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)


def _ack(result, offset):
    _require(isinstance(result, dict) and type(result.get("nextOffset")) is int
             and result["nextOffset"] == offset)


async def upload(call, path, to) -> dict:
    _name(to)
    source = Path(path)
    info = source.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT:
        raise TransferError("Select a regular file up to 100 MiB")
    version = _version(info)
    size = info.st_size
    with open(source, "rb", opener=_open_source) as stream:
        _unchanged(source, stream, version)
        digest = hashlib.sha256()
        while data := stream.read(CHUNK):
            digest.update(data)
            _unchanged(source, stream, version)
        _unchanged(source, stream, version)
        stream.seek(0)
        begin = await call("icloud_upload_begin", dict(path=to, size=size,
                                                       sha256=digest.hexdigest()))
        transfer_id = _transfer_id(begin)
        try:
            _ack(begin, 0)
            sent = hashlib.sha256()
            offset = 0
            _unchanged(source, stream, version)
            while data := stream.read(CHUNK):
                args = dict(transferId=transfer_id, offset=offset,
                            content=base64.b64encode(data).decode())
                result = await _chunk(call, "icloud_upload_chunk", args)
                offset += len(data)
                sent.update(data)
                _ack(result, offset)
                _unchanged(source, stream, version)
            if offset != size or sent.digest() != digest.digest():
                raise TransferError("Source file changed")
            _unchanged(source, stream, version)
            try:
                result = await call("icloud_upload_finish", dict(transferId=transfer_id))
                _require(isinstance(result, dict) and result.get("path") == to
                         and type(result.get("size")) is int and result["size"] == size)
            except Exception:
                raise TransferError("Upload not confirmed. Check the destination before retrying.") from None
            return dict(success=True, path=to, size=size)
        finally:
            await _close(call, transfer_id)
