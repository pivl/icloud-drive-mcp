"""Grant-bound snapshots and upload reservations, serialized with legacy transfers."""
import base64
import contextlib
import hashlib
import mimetypes
import os
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import BinaryIO

from .online import is_folder
from .paths import split_path

CHUNK = 262144
IDLE_SECONDS = 900
UNKNOWN = 'Upload outcome uncertain; check destination before starting another upload'


class TransferError(ValueError):
    """Fixed messages safe to return to MCP clients."""


class NamedStream:
    def __init__(self, file, name):
        self.file, self.name = file, name

    # requests checks the read protocol statically on Python 3.12.
    def read(self, size=-1):
        return self.file.read(size)

    def __getattr__(self, attr):
        return getattr(self.file, attr)


@dataclass
class Transfer:
    grant: str
    direction: str
    path: str
    size: int
    sha256: str
    file: BinaryIO
    touched: float = field(default_factory=time.monotonic)
    offset: int = 0
    last: int = -1
    uncertain: bool = False
    done: bool = False
    parent_id: str | None = None


def check_path(path):
    if (not path or len(path.encode()) > 4096 or '/'.join(split_path(path)) != path
            or re.match(r'^[A-Za-z]:', path)):
        raise TransferError('Invalid relative Drive path')


def file_size(node):
    # pyicloud reports None for numeric zero.
    size = node.size
    if size is None and getattr(node, 'data', {}).get('size') == 0:
        return 0
    return size


class BinaryTransfers:
    def __init__(self, service, exchange):
        self.service = service
        self.x = exchange
        self.entries: dict[str, Transfer] = {}
        try:
            os.mkdir('.binary', 0o700, dir_fd=exchange.fd)
        except FileExistsError:
            pass
        self.fd = os.open('.binary', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=exchange.fd)
        # A crash between exclusive creation and unlink may leave one orphan.
        for name in os.listdir(self.fd):
            if re.fullmatch(r'part-[0-9a-f]{48}', name):
                os.unlink(name, dir_fd=self.fd)

    def _new(self, grant, direction, path, size, sha):
        if len(self.entries) >= 512:
            raise TransferError('Transfer registry full')
        if type(size) is not int or not 0 <= size <= self.x.max_file:
            raise TransferError('Invalid transfer size')
        key = secrets.token_hex(24)
        try:
            self.x.reserve(key, size)
        except ValueError:
            raise TransferError('Exchange quota exceeded') from None
        name = 'part-' + key
        try:
            fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_RDWR, 0o600, dir_fd=self.fd)
            try:
                # The open descriptor is the only reference, even across interrupted requests.
                os.unlink(name, dir_fd=self.fd)
                file = os.fdopen(fd, 'w+b')
            except BaseException:
                os.close(fd)
                raise
            self.entries[key] = Transfer(grant, direction, path, size, sha, file)
            return key
        except BaseException:
            self.x.reservations.pop(key)
            raise

    def _get(self, grant, key, direction=None):
        entry = self.entries.get(key)
        if entry and time.monotonic() - entry.touched >= IDLE_SECONDS:
            self._discard(key)
            entry = None
        if not entry or entry.grant != grant or (direction and entry.direction != direction):
            raise TransferError('Transfer unavailable')
        entry.touched = time.monotonic()
        return entry

    def _release(self, key):
        self.x.reservations.pop(key, None)
        self.entries[key].file.close()

    def _discard(self, key):
        self._release(key)
        del self.entries[key]

    def expire(self):
        with self.x.lock:
            for key, entry in list(self.entries.items()):
                if time.monotonic() - entry.touched >= IDLE_SECONDS:
                    self._discard(key)

    def shutdown(self):
        with self.x.lock:
            for key in list(self.entries):
                self._discard(key)
            os.close(self.fd)

    def close(self, grant, key):
        with self.x.lock:
            self._get(grant, key)
            self._discard(key)
            return {'closed': True}

    def _resolve(self, path):
        # pyicloud caches child lists indefinitely, even across external moves.
        node = self.service._root()
        for part in split_path(path):
            if not is_folder(node):
                raise TransferError('Invalid parent folder')
            matches = [c for c in node.get_children(force=True) if c.name == part]
            if len(matches) != 1:
                raise TransferError('Missing or ambiguous Drive path')
            node = matches[0]
        return node

    def _snapshot(self, grant, path):
        check_path(path)
        node = self._resolve(path)
        if is_folder(node) or node.name != path.split('/')[-1]:
            raise TransferError('Expected an exact Drive file name')
        key = self._new(grant, 'download', path, file_size(node), '')
        entry = self.entries[key]
        try:
            digest = hashlib.sha256()
            with contextlib.closing(self.service._open_online(node)) as source:
                while data := source.read(CHUNK):
                    if entry.file.tell() + len(data) > entry.size:
                        raise TransferError('Drive file size changed')
                    entry.file.write(data)
                    digest.update(data)
            if entry.file.tell() != entry.size:
                raise TransferError('Incomplete Drive file')
            entry.sha256 = digest.hexdigest()
            entry.touched = time.monotonic()
            return key
        except BaseException:
            self._discard(key)
            raise

    def download(self, grant, path=None, key=None, offset=None, length=CHUNK):
        with self.x.lock:
            if not 1 <= length <= CHUNK:
                raise TransferError('Invalid chunk length')
            if path is not None and key is None and offset is None:
                key, offset = self._snapshot(grant, path), 0
            elif path is not None or key is None or offset is None:
                raise TransferError('Supply path or transferId and offset')
            entry = self._get(grant, key, 'download')
            if not 0 <= offset <= entry.size:
                raise TransferError('Invalid offset')
            entry.file.seek(offset)
            data = entry.file.read(length)
            end = offset + len(data)
            name = entry.path.split('/')[-1]
            return dict(name=name, mimeType=mimetypes.guess_type(name)[0] or 'application/octet-stream',
                        size=entry.size, sha256=entry.sha256, encoding='base64',
                        content=base64.b64encode(data).decode('ascii'), offset=offset,
                        nextOffset=end, eof=end == entry.size, transferId=key)

    def begin(self, grant, path, size, sha256):
        check_path(path)
        if not re.fullmatch('[a-fA-F0-9]{64}', sha256):
            raise TransferError('Invalid SHA-256')
        with self.x.lock:
            folder = self._resolve(path.rpartition('/')[0])
            if not is_folder(folder):
                raise TransferError('Invalid parent folder')
            key = self._new(grant, 'upload', path, size, sha256.lower())
            self.entries[key].parent_id = getattr(folder, 'data', {}).get('drivewsid')
            return dict(transferId=key, nextOffset=0)

    def chunk(self, grant, key, offset, content):
        with self.x.lock:
            entry = self._get(grant, key, 'upload')
            if entry.done or entry.uncertain or not content or len(content) > 4*((CHUNK+2)//3):
                raise TransferError('Invalid upload chunk')
            try:
                data = base64.b64decode(content, validate=True)
            except ValueError:
                raise TransferError('Invalid Base64') from None
            if len(data) > CHUNK or base64.b64encode(data).decode('ascii') != content:
                raise TransferError('Invalid upload chunk')
            end = offset + len(data)
            if offset == entry.offset and end <= entry.size:
                entry.file.seek(offset)
                entry.file.write(data)
                entry.last, entry.offset = offset, end
            elif offset >= 0 and offset == entry.last and end == entry.offset:
                entry.file.seek(offset)
                if entry.file.read(len(data)) != data:
                    raise TransferError('Repeated chunk differs')
            else:
                raise TransferError('Invalid upload offset or size')
            return dict(nextOffset=end)

    def finish(self, grant, key):
        with self.x.lock:
            entry = self._get(grant, key, 'upload')
            result = dict(path=entry.path, size=entry.size)
            if entry.done:
                return result
            if entry.uncertain:
                raise TransferError(UNKNOWN)
            try:
                entry.file.seek(0, os.SEEK_END)
                if entry.file.tell() != entry.size or entry.offset != entry.size:
                    raise TransferError('Incomplete upload')
                entry.file.seek(0)
                if hashlib.file_digest(entry.file, 'sha256').hexdigest() != entry.sha256:
                    raise TransferError('SHA-256 mismatch')
                entry.file.seek(0)
                parent, _, name = entry.path.rpartition('/')
                folder = self._resolve(parent)
                if not is_folder(folder) or getattr(folder, 'data', {}).get('drivewsid') != entry.parent_id:
                    raise TransferError('Destination folder changed')
                if any(c.name.casefold() == name.casefold() for c in folder.get_children(force=True)):
                    raise TransferError('Destination already exists')
                entry.uncertain = True
                try:
                    folder.upload(NamedStream(entry.file, name))
                    files = folder.get_children(force=True)
                    if not any(c.name == name and not is_folder(c) and file_size(c) == entry.size for c in files):
                        raise TransferError(UNKNOWN)
                except Exception:
                    raise TransferError(UNKNOWN) from None
                finally:
                    self._release(key)
                entry.done, entry.uncertain = True, False
                return result
            finally:
                entry.touched = time.monotonic()
