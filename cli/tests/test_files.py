import asyncio
import base64
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from icloud_bridge.files import TransferError, download, upload


REMOTE = "folder/тест.zip"
READ = "icloud_download_file_content"
CLOSE = "icloud_transfer_close"


def page(data, start=0, **changes):
    chunk = data[start:start + 262144]
    end = start + len(chunk)
    result = dict(transferId="id", name="тест.zip", mimeType="application/zip",
                  size=len(data), sha256=hashlib.sha256(data).hexdigest(),
                  encoding="base64", content=base64.b64encode(chunk).decode(),
                  offset=start, nextOffset=end, eof=end == len(data))
    return result | changes


class FileTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "source"
        self.dst = self.root / "тест.zip"

    async def test_roundtrip(self):
        for size in (0, 1, 262143, 262144, 262145):
            data = (b"PK\x03\x04\xff%PDF-" + bytes(range(256)) * 1024)[:size]
            self.src.write_bytes(data)
            received = bytearray()
            closed = []

            async def call(tool, args):
                if tool == "icloud_upload_begin":
                    self.assertEqual(args, dict(path=REMOTE, size=size,
                                                sha256=hashlib.sha256(data).hexdigest()))
                    return dict(transferId="id", nextOffset=0)
                if tool == "icloud_upload_chunk":
                    self.assertEqual(args["offset"], len(received))
                    self.assertEqual(args["transferId"], "id")
                    chunk = base64.b64decode(args["content"], validate=True)
                    self.assertTrue(0 < len(chunk) <= 262144)
                    received.extend(chunk)
                    return dict(nextOffset=len(received))
                if tool == "icloud_upload_finish":
                    self.assertEqual(args, dict(transferId="id"))
                    return dict(path=REMOTE, size=len(received), extra="private")
                if tool == READ:
                    if "offset" in args:
                        self.assertEqual(args["transferId"], "id")
                    else:
                        self.assertEqual(args["path"], REMOTE)
                    return page(received, args.get("offset", 0))
                self.assertEqual(tool, CLOSE)
                closed.append(args)
                return {}

            self.assertEqual(await upload(call, self.src, REMOTE),
                             dict(success=True, path=REMOTE, size=size))
            self.assertEqual(received, data)
            self.assertEqual(await download(call, REMOTE, self.root),
                             dict(success=True, path=str(self.dst), size=size))
            self.assertEqual(self.dst.read_bytes(), data)
            self.assertEqual(self.dst.stat().st_mode & 0o777, 0o600)
            self.assertEqual(closed, [dict(transferId="id")] * 2)
            self.dst.unlink()

    async def test_invalid_page_never_published(self):
        data = b"x" * 262145
        for bad in [dict(name="../other"), dict(transferId="other"), dict(size=0),
                    dict(mimeType="other"), dict(encoding="hex"), dict(offset=1),
                    dict(nextOffset=0), dict(eof=False), dict(content="!!eA=="),
                    dict(content="eQ=="), dict(sha256="0" * 64)]:
            closed = []

            async def call(tool, args):
                if tool == CLOSE:
                    closed.append(args)
                    return {}
                return page(data, 262144, **bad) if "offset" in args else page(data)

            with self.subTest(bad=bad), self.assertRaises(TransferError):
                await download(call, REMOTE, self.root)
            self.assertEqual(list(self.root.iterdir()), [])
            self.assertEqual(closed, [dict(transferId="id")])

    async def test_collision_at_publication(self):
        async def call(tool, args):
            if tool == READ:
                self.dst.write_bytes(b"concurrent")
                return page(b"new")
            return {}

        with self.assertRaises(TransferError):
            await download(call, REMOTE, self.root)
        self.assertEqual(self.dst.read_bytes(), b"concurrent")
        self.assertEqual(list(self.root.iterdir()), [self.dst])
        await download(call, REMOTE, self.root, overwrite=True)
        self.assertEqual(self.dst.read_bytes(), b"new")

    async def test_retry_exhaustion_cleans_up(self):
        attempts = []
        closed = []

        async def call(tool, args):
            if tool == CLOSE:
                closed.append(args)
                return {}
            if "offset" not in args:
                return page(b"x" * 262145)
            attempts.append(args)
            exc = TimeoutError()
            exc.retry_after = 5
            raise exc

        with patch("asyncio.sleep") as sleep, self.assertRaises(TimeoutError):
            await download(call, REMOTE, self.root)
        self.assertEqual([a.args for a in sleep.await_args_list], [(5,)] * 3)
        self.assertEqual(attempts, [dict(transferId="id", offset=262144, length=262144)] * 4)
        self.assertEqual(closed, [dict(transferId="id")])
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_reject_unsafe_paths_and_non_regular_sources(self):
        async def unexpected(*args):
            self.fail("unexpected network operation")

        for path in ("", ".", "a/..", "../b", "a//b", "/a", "a\\b", "a/"):
            with self.assertRaises(TransferError):
                await download(unexpected, path, self.root)
        self.src.touch()
        self.dst.symlink_to(self.src)
        for src in (self.root, self.dst):
            with self.assertRaises(TransferError):
                await upload(unexpected, src, REMOTE)
        with self.src.open("wb") as stream:
            stream.truncate(104857601)
        with self.assertRaises(TransferError):
            await upload(unexpected, self.src, REMOTE)

    async def test_change_during_last_chunk_prevents_finish(self):
        self.src.write_bytes(b"before")
        tools = []

        async def call(tool, args):
            tools.append(tool)
            if tool == "icloud_upload_begin":
                return dict(transferId="id", nextOffset=0)
            if tool == "icloud_upload_chunk":
                self.src.write_bytes(b"after!")
                return dict(nextOffset=6)
            return {}

        with self.assertRaises(TransferError):
            await upload(call, self.src, REMOTE)
        self.assertEqual(tools, ["icloud_upload_begin", "icloud_upload_chunk", CLOSE])

    async def test_uncertain_finish_is_safe_and_not_repeated(self):
        self.src.touch()
        tools = []

        async def call(tool, args):
            tools.append(tool)
            if tool == "icloud_upload_begin":
                return dict(transferId="id", nextOffset=0)
            raise TimeoutError("private")

        with self.assertRaisesRegex(TransferError, "destination") as caught:
            await upload(call, self.src, REMOTE)
        self.assertNotIn("private", str(caught.exception))
        self.assertEqual(tools, ["icloud_upload_begin", "icloud_upload_finish", CLOSE])

    async def test_exact_limit_and_lost_acknowledgement(self):
        size = 104857600
        with self.src.open("wb") as stream:
            stream.truncate(size)
        accepted = 0
        attempts = 0

        async def call(tool, args):
            nonlocal accepted, attempts
            if tool == "icloud_upload_begin":
                self.assertEqual(args["size"], size)
                return dict(transferId="id", nextOffset=0)
            if tool == "icloud_upload_chunk":
                await asyncio.sleep(0)
                attempts += 1
                chunk = base64.b64decode(args["content"], validate=True)
                self.assertEqual(chunk, bytes(262144))
                if attempts == 2:
                    self.assertEqual(args["offset"], 0)
                else:
                    self.assertEqual(args["offset"], accepted)
                    accepted += len(chunk)
                if attempts == 1:
                    exc = TimeoutError()
                    exc.retry_after = 0
                    raise exc
                return dict(nextOffset=accepted)
            if tool == "icloud_upload_finish":
                return dict(path=REMOTE, size=accepted)
            return {}

        result = await upload(call, self.src, REMOTE)
        self.assertEqual(result["size"], size)
        self.assertEqual(attempts, 401)
