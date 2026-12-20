import asyncio
import base64
import hashlib
import io
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mcp.shared.auth import OAuthClientInformationFull
from starlette.testclient import TestClient

from app.engine.config import Config
from app.engine.service import DriveService
from app.server import build_server, public_app


def digest(data):
    return hashlib.sha256(data).hexdigest()


class Folder:
    type = 'folder'

    def __init__(self):
        self.files = []
        self.uploads = 0

    def get_children(self, force=False):
        return self.files

    def add(self, name, data):
        self.files.append(SimpleNamespace(name=name, type='file', size=len(data),
                                          open=lambda stream: SimpleNamespace(raw=io.BytesIO(data))))

    def upload(self, stream):
        self.uploads += 1
        self.add(stream.name, stream.read())


class BinaryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = Folder()
        svc = DriveService(Config(None, self.root, None, transfer_root=self.root/'exchange'),
                           lambda cfg: SimpleNamespace(drive=SimpleNamespace(root=self.folder)))
        self.x = svc._transfers()
        self.addCleanup(self.x.close)
        self.b = svc.binary
        self.addCleanup(self.b.shutdown)

    def test_replaced_folder(self):
        a,b = Folder(),Folder()
        for index,child in enumerate((a,b)):
            child.name = 'folder'
            child.data = {'drivewsid': str(index)}
            child.add('test.pdf', bytes([index]))
        self.folder.get_children = lambda force=False: [b if force else a]
        self.assertEqual(self.b.download('a', 'folder/test.pdf')['content'], 'AQ==')
        key = self.b.begin('a','folder/new',0,digest(b''))['transferId']
        self.folder.get_children = lambda force=False: [a]
        with self.assertRaisesRegex(ValueError, 'folder changed'):
            self.b.finish('a', key)
        self.assertEqual(a.uploads + b.uploads, 0)

    def test_roundtrip(self):
        for size in (0, 1, 262143, 262144, 262145):
            data = (b'PK\x00\xff' * 65537)[:size]
            path = f'тест{size}.zip'
            key = self.b.begin('a', path, size, digest(data))['transferId']
            for start in range(0, size, 262144):
                encoded = base64.b64encode(data[start:start+262144]).decode()
                for _ in range(2):
                    self.assertEqual(self.b.chunk('a', key, start, encoded)['nextOffset'],
                                     min(size, start+262144))
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(lambda _: self.b.finish('a', key), range(2)))
            self.assertEqual(results, [dict(path=path, size=size)]*2)
            result = self.b.download('a', path)
            self.folder.files.clear()
            self.assertEqual(result['sha256'], digest(data))
            out = base64.b64decode(result['content'])
            while not result['eof']:
                result = self.b.download('a', None, result['transferId'], len(out))
                out += base64.b64decode(result['content'])
            self.assertEqual(out, data)
            self.b.close('a', result['transferId'])
        self.assertEqual(self.folder.uploads, 5)

    def test_limits_and_legacy_quota(self):
        limit = 100*1024**2
        with self.assertRaises(ValueError):
            self.b.begin('a', 'f', limit+1, digest(b''))
        self.x.quota = limit
        key = self.b.begin('a', 'f', limit, digest(b''))['transferId']
        with self.assertRaises(ValueError):
            self.x.write('legacy', io.BytesIO(b'x'))
        with self.assertRaises(ValueError):
            self.b.begin('a', 'g', 1, digest(b'x'))
        self.b.close('a', key)
        self.x.write('legacy', io.BytesIO(b'x'))
        with self.assertRaises(ValueError):
            self.b.begin('a', 'f', limit, digest(b''))
        self.x.max_files = 1
        with self.assertRaises(ValueError):
            self.b.begin('a', 'f', 0, digest(b''))
        with self.x.open('legacy') as stream:
            self.assertEqual(stream.read(), b'x')

    def test_private_storage_and_restart(self):
        path = self.x.root / '.binary'
        key = self.b.begin('a', 'doc', 1, digest(b'x'))['transferId']
        info = os.fstat(self.b.entries[key].file.fileno())
        self.assertEqual(info.st_mode & 0o777, 0o600)
        self.assertEqual(info.st_nlink, 0)
        with self.assertRaises(ValueError):
            self.x.open('.binary')
        orphan = path / ('part-' + 'a'*48)
        orphan.touch()
        keep = path / 'unrelated'
        keep.touch()
        from app.engine.binary import BinaryTransfers
        BinaryTransfers(None, self.x).shutdown()
        self.assertTrue(keep.exists())
        self.assertFalse(orphan.exists())
        path.rename(self.x.root / 'saved')
        path.symlink_to(self.root)
        with self.assertRaises(OSError):
            BinaryTransfers(None, self.x)

    def test_short_snapshot_releases_and_wrong_upload_size_is_uncertain(self):
        self.x.quota = 2
        self.folder.add('short', b'x')
        self.folder.files[0].size = 2
        with self.assertRaises(ValueError):
            self.b.download('a', 'short')
        key = self.b.begin('a', 'other', 2, digest(b'xx'))['transferId']
        self.b.chunk('a', key, 0, 'eHg=')
        self.folder.upload = lambda stream: self.folder.add(stream.name, b'x')
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, 'check destination'):
                self.b.finish('a', key)
        self.assertEqual(len(self.folder.files), 2)
        self.x.write('legacy', io.BytesIO(b'xx'))

    def test_bad_chunks_and_changed_file(self):
        key = self.b.begin('a', 'file', 2, digest(b'zz'))['transferId']
        for offset, content in [(1,'eA=='),(0,''),(0,'eB=='),(0,'!'),(0,'AAAA')]:
            with self.assertRaises(ValueError):
                self.b.chunk('a', key, offset, content)
        self.b.chunk('a', key, 0, 'eA==')
        with self.assertRaises(ValueError):
            self.b.chunk('a', key, 0, 'eQ==')
        with self.assertRaises(ValueError):
            self.b.finish('a', key)
        self.b.chunk('a', key, 1, 'eQ==')
        with self.assertRaises(ValueError):
            self.b.finish('a', key)
        self.assertFalse(self.folder.files)

    def test_collision_and_unknown_result(self):
        key = self.b.begin('a', 'file', 0, digest(b''))['transferId']
        self.folder.add('FILE', b'x')
        with self.assertRaises(ValueError):
            self.b.finish('a', key)
        self.folder.files.clear()
        def interrupted(stream):
            self.folder.uploads += 1
            raise OSError('private')
        self.folder.upload = interrupted
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, 'check destination'):
                self.b.finish('a', key)
        self.assertEqual(self.folder.uploads, 1)

    def test_ranges_ownership_and_expiry(self):
        self.folder.add('a.pdf', b'abc')
        for path in ('/a.pdf', '../a.pdf', 'a\\b', ''):
            with self.assertRaises(ValueError):
                self.b.download('a', path)
        key = self.b.download('a', 'a.pdf', length=1)['transferId']
        for args in [('a.pdf',key,1), (None,key,-1), (None,key,4), (None,key,0,262145)]:
            with self.assertRaises(ValueError):
                self.b.download('a', *args)
        with self.assertRaises(ValueError):
            self.b.finish('a', key)
        with self.assertRaises(ValueError) as foreign:
            self.b.close('b', key)
        with patch('app.engine.binary.time.monotonic', return_value=10**12):
            self.b.expire()
        with self.assertRaises(ValueError) as expired:
            self.b.close('a', key)
        self.assertEqual(str(foreign.exception), str(expired.exception))


class WireTests(unittest.TestCase):
    def test_refresh_and_grant_isolation(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,
                DATA_DIR=tmp, TRANSFER_ROOT=tmp+'/exchange', SETUP_PASSWORD='sample',
                PUBLIC_URL='https://bridge.example.test'), patch.object(DriveService, '_root', return_value=Folder()):
            mcp, provider = build_server()
            self.addCleanup(provider.close)
            meta = OAuthClientInformationFull(client_id='test', redirect_uris=['https://client.example/callback'],
                    token_endpoint_auth_method='none', grant_types=['authorization_code','refresh_token'],
                    response_types=['code'])
            asyncio.run(provider.register_client(meta))
            provider.approve_client('test')
            first, refresh = provider._mint_token_pair('test', ['icloud-drive'], None)
            other, _ = provider._mint_token_pair('test', ['icloud-drive'], None)
            with TestClient(public_app(mcp, provider), base_url='https://bridge.example.test') as c:
                def call(token, name, **args):
                    response = c.post('/mcp', headers={'Authorization':'Bearer '+token,
                            'Accept':'application/json, text/event-stream'},
                            json={'jsonrpc':'2.0','id':1,'method':'tools/call',
                                  'params':{'name':'icloud_'+name,'arguments':args}})
                    return response.json()['result']
                start = call(first.token, 'upload_begin', path='f', size=1, sha256=digest(b'x'))
                self.assertFalse(start.get('isError'), start)
                key = start['structuredContent']['transferId']
                self.assertTrue(call(other.token, 'transfer_close', transferId=key)['isError'])
                renewed = asyncio.run(provider.exchange_refresh_token(meta, refresh, ['icloud-drive'])).access_token
                bad = call(renewed, 'upload_chunk', transferId=key, offset=0, content='private!')
                self.assertTrue(bad['isError'])
                self.assertNotIn('private!', str(bad))
                call(renewed, 'upload_chunk', transferId=key, offset=0, content='eA==')
                self.assertEqual(call(renewed, 'upload_finish', transferId=key)['structuredContent']['size'], 1)
                result = call(renewed, 'download_file_content', path='f')['structuredContent']
                self.assertEqual(result['content'], 'eA==')
                self.assertFalse(call(renewed, 'transfer_close', transferId=result['transferId']).get('isError'))

class MultipartTests(unittest.TestCase):
    def test_requests_recognizes_named_stream(self):
        import requests
        from app.engine.binary import NamedStream
        payload = b'\x00\xffmultipart bytes'
        with tempfile.TemporaryFile() as temp:
            temp.write(payload)
            temp.seek(0)
            stream = NamedStream(temp, 'archive.zip')
            request = requests.Request('POST', 'https://example.test', files={stream.name:stream})
            body = request.prepare().body
            self.assertIn(payload, body)
            self.assertIn(b'filename="archive.zip"', body)
