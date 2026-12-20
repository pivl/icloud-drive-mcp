import asyncio
import os
import re
import tempfile
import unittest
from pathlib import Path
from starlette.testclient import TestClient
from mcp.shared.auth import OAuthClientInformationFull
from app.oauth_provider import BridgeAuthProvider
from app.admin import admin_app
from app.server import build_server, public_app

class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        os.environ.update(DATA_DIR=self.tmp.name,PUBLIC_URL='https://bridge.example.test',SETUP_PASSWORD='review-pass',TRANSFER_ROOT=str(Path(self.tmp.name)/'transfers'))
        self.mcp,self.p=build_server()
        self.meta=OAuthClientInformationFull(client_id='test',client_name='<script>client</script>',redirect_uris=['https://client.example/callback'],token_endpoint_auth_method='none',grant_types=['authorization_code','refresh_token'],response_types=['code'])
        asyncio.run(self.p.register_client(self.meta))
        self.admin_headers={'X-Remote-User-Id':'admin-id','X-Remote-User-Groups':'system-admin','Host':'home.example.test'}
    def tearDown(self):self.p.close();self.tmp.cleanup()
    def test_ingress_peer_and_admin_required(self):
        with TestClient(admin_app(self.p),client=('198.51.100.5',1234)) as c:
            self.assertEqual(c.get('/',headers=self.admin_headers).status_code,403)
        with TestClient(admin_app(self.p),client=('172.30.32.2',1234)) as c:
            self.assertEqual(c.get('/').status_code,403)
            self.assertEqual(c.get('/',headers=self.admin_headers).status_code,200)
    def test_csrf_approval_and_revoke(self):
        with TestClient(admin_app(self.p),client=('172.30.32.2',1234)) as c:
            page=c.get('/',headers=self.admin_headers)
            self.assertNotIn('<script>client</script>',page.text)
            self.assertEqual(c.post('/action',headers=self.admin_headers,data={'action':'approve','id':'test'}).status_code,403)
            csrf=re.search(r'name="csrf" value="([^"]+)"',page.text).group(1)
            self.assertEqual(c.post('/action',headers=self.admin_headers,data={'csrf':csrf,'action':'approve','id':'test'},follow_redirects=False).status_code,303)
            access,refresh=self.p._mint_token_pair('test',['icloud-drive'],None)
            grant=self.p.list_admin()['grants'][0]['id']
            c.post('/action',headers=self.admin_headers,data={'csrf':csrf,'action':'revoke','id':grant})
            self.assertIsNone(asyncio.run(self.p.load_access_token(access.token)))
            self.assertIsNone(asyncio.run(self.p.load_refresh_token(self.meta,refresh.token)))
    def test_public_no_admin_and_requires_token(self):
        with TestClient(public_app(self.mcp,self.p),base_url='https://bridge.example.test') as c:
            for path in ['/admin','/action']:
                self.assertEqual(c.get(path).status_code,404)
            self.assertEqual(c.post('/mcp',json={'jsonrpc':'2.0','id':1,'method':'tools/list'}).status_code,401)
            self.assertIn('revocation_endpoint',c.get('/.well-known/oauth-authorization-server').json())
    def test_valid_revocation_http_and_storage_failure(self):
        self.p.approve_client('test')
        access,refresh=self.p._mint_token_pair('test',['icloud-drive'],None)
        with TestClient(public_app(self.mcp,self.p),base_url='https://bridge.example.test') as c:
            r=c.post('/revoke',data={'client_id':'test','token':access.token})
            self.assertEqual(r.status_code,200)
            self.assertIsNone(asyncio.run(self.p.load_access_token(access.token)))
            self.assertIsNone(asyncio.run(self.p.load_refresh_token(self.meta,refresh.token)))
            self.assertEqual(c.post('/token',data={'client_id':'test','grant_type':'refresh_token','refresh_token':refresh.token}).status_code,400)
    def test_full_oauth_approval_pkce_usage_and_revoke(self):
        import base64,hashlib
        from urllib.parse import urlparse,parse_qs
        verifier='v'*64
        challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        with TestClient(public_app(self.mcp,self.p),base_url='https://bridge.example.test') as c:
            r=c.get('/authorize',params={'client_id':'test','redirect_uri':'https://client.example/callback','response_type':'code','code_challenge':challenge,'code_challenge_method':'S256'},follow_redirects=False)
            self.assertEqual(r.status_code,302)
            location=r.headers['location']
            page=c.get(location)
            self.assertNotIn('<script>client</script>',page.text)
            self.assertNotIn('name="password"',page.text)
            self.p.approve_client('test')
            page=c.get(location)
            self.assertIn("form-action 'self' https://client.example",page.headers['content-security-policy'])
            csrf=re.search(r'name="csrf" value="([^"]+)"',page.text).group(1)
            self.assertEqual(c.post(location,data={'password':'review-pass','csrf':'bad'}).status_code,401)
            approved=c.post(location,data={'password':'review-pass','csrf':csrf},follow_redirects=False)
            self.assertEqual(approved.status_code,302)
            code=parse_qs(urlparse(approved.headers['location']).query)['code'][0]
            body={'grant_type':'authorization_code','client_id':'test','code':code,'redirect_uri':'https://client.example/callback','code_verifier':verifier}
            token=c.post('/token',data=body)
            self.assertEqual(token.status_code,200)
            token=token.json()
            self.assertEqual(c.post('/token',data=body).status_code,400)
            r=c.post('/mcp',headers={'Authorization':'Bearer '+token['access_token'],'Accept':'application/json, text/event-stream'},json={'jsonrpc':'2.0','id':1,'method':'tools/list'})
            self.assertEqual(r.status_code,200)
            self.assertIsNotNone(self.p.list_admin()['grants'][0]['last_used'])
            self.assertEqual(c.post('/revoke',data={'client_id':'test','token':token['refresh_token']}).status_code,200)
            self.assertEqual(c.post('/mcp',headers={'Authorization':'Bearer '+token['access_token']},json={'jsonrpc':'2.0','id':1,'method':'tools/list'}).status_code,401)

    def test_anonymous_traffic_cannot_exhaust_authenticated_quota(self):
        self.p.approve_client('test')
        access,_=self.p._mint_token_pair('test',['icloud-drive'],None)
        with TestClient(public_app(self.mcp,self.p),base_url='https://bridge.example.test') as c:
            for _ in range(601):c.get('/unknown')
            r=c.post('/mcp',headers={'Authorization':'Bearer '+access.token,'Accept':'application/json, text/event-stream'},json={'jsonrpc':'2.0','id':1,'method':'tools/list'})
            self.assertEqual(r.status_code,200)
            self.assertEqual(c.post('/revoke',data={'client_id':'test','token':access.token}).status_code,200)

    def test_login_form_preserves_origin_without_leaking_login_query(self):
        with TestClient(public_app(self.mcp,self.p),base_url='https://bridge.example.test') as c:
            page=c.get('/login?lid=invalid')
            self.assertEqual(page.headers['referrer-policy'],'strict-origin')
            same=c.post('/login?lid=invalid',headers={'Origin':'https://bridge.example.test'},data={'password':'wrong'})
            self.assertEqual(same.status_code,400)
            for origin in ('null','https://evil.example'):
                self.assertEqual(c.post('/login?lid=invalid',headers={'Origin':origin},data={'password':'wrong'}).status_code,403)

    def test_body_limit_and_host_validation(self):
        with TestClient(public_app(self.mcp,self.p),base_url='https://bridge.example.test') as c:
            self.assertEqual(c.post('/register',content=b'x'*9000).status_code,413)
            self.assertEqual(c.get('/',headers={'Host':'evil.example'}).status_code,400)
