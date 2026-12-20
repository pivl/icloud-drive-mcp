import asyncio
import contextlib
import io
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx2
from mcp.shared.auth import OAuthClientInformationFull
from app.server import build_server, public_app
from icloud_bridge import main


class CommandTests(unittest.TestCase):
    def invoke(self, args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main.main(args + ['--json'])
        self.assertEqual(err.getvalue(), '')
        self.assertNotIn('secret', out.getvalue())
        self.assertNotIn('c2VjcmV0', out.getvalue())
        return code, json.loads(out.getvalue())

    def test_error_is_safe(self):
        with patch.object(main, 'execute', side_effect=ValueError('secret c2VjcmV0')):
            code, result = self.invoke(['download', 'x', '--to', '.'])
        self.assertEqual(code, 1)
        self.assertFalse(result['success'])

    def test_mcp_sdk_roundtrip(self):
        url = 'https://bridge.example.test'
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            'DATA_DIR': tmp, 'PUBLIC_URL': url, 'TRANSFER_ROOT': tmp + '/transfers',
            'SETUP_PASSWORD': 'fixture-only',
        }):
            server, provider = build_server()
            self.addCleanup(provider.close)
            meta = OAuthClientInformationFull(client_id='test', client_name='CLI',
                redirect_uris=['http://127.0.0.1:8000/callback'], token_endpoint_auth_method='none',
                grant_types=['authorization_code','refresh_token'], response_types=['code'])
            asyncio.run(provider.register_client(meta))
            provider.approve_client('test')
            access, _ = provider._mint_token_pair('test', ['icloud-drive'], None)
            app = public_app(server, provider)
            broken = False
            class Interrupted(httpx2.ASGITransport):
                async def handle_async_request(self, request):
                    nonlocal broken
                    if not broken and b'icloud_upload_chunk' in request.content:
                        broken = True
                        raise httpx2.ReadError('secret')
                    return await super().handle_async_request(request)
            async def run():
                async with app.app.router.lifespan_context(app.app):
                    async with main.connection(url + '/mcp', access.token,
                                               Interrupted(app=app)) as call:
                        with patch('app.server.DriveService.status', return_value={
                            'apple_id':'secret', 'online':True, 'online_error':'c2VjcmV0'}):
                            result = await main.dispatch(main.parse(['status']), call)
                            self.assertEqual(result, {'online':True})
                        with patch('app.server.DriveService.list', return_value=[{'name':'ok'}]):
                            self.assertEqual(await main.dispatch(main.parse(['ls']), call), [{'name':'ok'}])
                        # Keep SDK, HTTP guard, OAuth, disk and transfer code real.
                        remote = []
                        def publish(stream):
                            data = stream.read()
                            remote.append(SimpleNamespace(name=stream.name, type='file', size=len(data),
                                open=lambda stream: SimpleNamespace(raw=io.BytesIO(data))))
                        folder = SimpleNamespace(type='folder', upload=publish, get_children=lambda **kw: remote)
                        source = Path(tmp) / 'source'
                        source.write_bytes(b'\xff' * 262144 + b'secret')
                        name = 'Пример 1.pdf'
                        with patch('app.server.DriveService._root', return_value=folder):
                            upload = await main.dispatch(main.parse(['upload',str(source),'--to',name]), call)
                            result = await main.dispatch(main.parse(['download',name,'--to',tmp]), call)
                            self.assertEqual(source.read_bytes(), (Path(tmp)/name).read_bytes())
                            for output in (upload, result):
                                self.assertEqual(set(output), {'success','path','size'})
                                self.assertEqual(output['size'], 262150)
            asyncio.run(run())
            self.assertTrue(broken)

    def test_refresh_once(self):
        seen = []
        def handler(request):
            seen.append((request.headers['authorization'], request.content))
            return httpx2.Response(401 if len(seen)==1 else 200)
        async def run():
            async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler),
                                         auth=main.Bearer('https://bridge.example.test/mcp', 'old')) as client:
                for _ in range(2):
                    response = await client.post('https://bridge.example.test/mcp', content=b'test')
                    self.assertEqual(response.status_code, 200)
        with patch('icloud_bridge.auth.renew', return_value='new') as renew:
            asyncio.run(run())
            renew.assert_called_once_with('https://bridge.example.test/mcp','old',None)
        self.assertEqual(seen, [('Bearer old',b'test'),('Bearer new',b'test'),('Bearer new',b'test')])

    def test_grouped_transfer_error(self):
        from icloud_bridge.files import TransferError
        error = ExceptionGroup('secret', [ExceptionGroup('secret', [TransferError('Check destination')])])
        with patch.object(main, 'execute', side_effect=error):
            code, result = self.invoke(['upload', 'x', '--to', 'y'])
        self.assertEqual(result['error'], 'Check destination')

    def test_metadata_only(self):
        async def call(tool, args):
            item = {'path':'ok', 'extra':'secret', 'size':{'unexpected':'secret'}}
            return item if tool == 'icloud_info' else [item]
        for args in (['ls'], ['info','ok']):
            result = asyncio.run(main.dispatch(main.parse(args), call))
            self.assertNotIn('secret', str(result))

    def test_retry_delay(self):
        self.assertIsNone(main.retry_delay(''))
        self.assertEqual(main.retry_delay('60'),60)
        with patch('time.time', return_value=0):
            self.assertEqual(main.retry_delay('Thu, 01 Jan 1970 00:01:00 GMT'),60)
