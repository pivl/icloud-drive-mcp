import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from mcp.shared.auth import OAuthClientInformationFull
from mcp.server.auth.provider import AuthorizationParams
from app.oauth_provider import BridgeAuthProvider

class OAuthTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)/'auth.sqlite'
        self.p = BridgeAuthProvider(self.path, 'test-password', 'https://bridge.example.test')
        self.client = OAuthClientInformationFull(client_id='test-client',client_name='<script>bad</script>',redirect_uris=['https://client.example/callback'],token_endpoint_auth_method='none',grant_types=['authorization_code','refresh_token'],response_types=['code'])
        await self.p.register_client(self.client)
    async def asyncTearDown(self):
        self.p.close()
        self.tmp.cleanup()
    async def issue(self):
        self.p.approve_client(self.client.client_id)
        return self.p._mint_token_pair(self.client.client_id,['icloud-drive'],None)
    async def test_unapproved_client_cannot_receive_tokens(self):
        with self.assertRaises(ValueError):
            self.p._mint_token_pair(self.client.client_id,['icloud-drive'],None)
    async def test_tokens_are_hashed_and_revocation_survives_restart(self):
        access, refresh = await self.issue()
        self.assertNotIn(access.token.encode(),self.path.read_bytes())
        self.assertNotIn(refresh.token.encode(),self.path.read_bytes())
        await self.p.revoke_token(access)
        self.assertIsNone(await self.p.load_access_token(access.token))
        self.assertIsNone(await self.p.load_refresh_token(self.client,refresh.token))
        other=BridgeAuthProvider(self.path,'test-password','https://bridge.example.test')
        self.assertIsNone(await other.load_access_token(access.token))
        other.close()
    async def test_ttl_and_resource_preserved(self):
        access,refresh=await self.issue()
        self.assertEqual(access.resource,'https://bridge.example.test/mcp')
        self.assertEqual(refresh.expires_at-access.expires_at,60*24*3600)
    async def test_admin_metadata_no_secrets_and_usage(self):
        access,refresh=await self.issue()
        self.p.record_used(access.token)
        text=json.dumps(self.p.list_admin())
        self.assertNotIn(access.token,text)
        self.assertNotIn(refresh.token,text)
        self.assertIn('last_used',text)
        self.assertIsNotNone(self.p.list_admin()['grants'][0]['last_used'])
    async def test_refresh_revoke_all(self):
        access,refresh=await self.issue()
        fresh=await self.p.exchange_refresh_token(self.client,refresh,['icloud-drive'])
        self.p.revoke_all()
        self.assertIsNone(await self.p.load_access_token(fresh.access_token))
        self.assertIsNone(await self.p.load_refresh_token(self.client,fresh.refresh_token))
    async def test_failed_revocation_is_not_partially_committed(self):
        import sqlite3
        access,refresh=await self.issue()
        self.p.store.db.execute("CREATE TRIGGER fail_delete BEFORE DELETE ON tokens BEGIN SELECT RAISE(ABORT,'simulated disk failure'); END")
        with self.assertRaises(sqlite3.DatabaseError):await self.p.revoke_token(access)
        self.assertIsNotNone(await self.p.load_access_token(access.token))
        self.assertIsNone(self.p.list_admin()['grants'][0]['revoked'])
    async def test_registration_quota_and_expiry(self):
        for i in range(9):
            c=self.client.model_copy(update={'client_id':'pending-'+str(i)})
            await self.p.register_client(c)
        with self.assertRaises(Exception):
            await self.p.register_client(self.client.model_copy(update={'client_id':'overflow'}))
        self.p.store.db.execute('UPDATE clients SET expires=0 WHERE approved=0')
        await self.p.register_client(self.client.model_copy(update={'client_id':'after-cleanup'}))
        self.assertEqual(len(self.p.list_admin()['clients']),1)

    async def test_untrusted_redirect_rejected(self):
        bad=self.client.model_copy(update={'client_id':'bad','redirect_uris':['http://attacker.example/callback']})
        with self.assertRaises(Exception):
            await self.p.register_client(bad)
