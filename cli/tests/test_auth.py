import base64
import hashlib
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from icloud_bridge import auth

A = "https://a.example/mcp"
B = "https://b.example/mcp"


class AuthTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(auth, "_LOCK", Path(tmp) / "lock"))
        self.data = {}
        self.store = Mock()
        self.store.get_password.side_effect = lambda s, k: self.data.get(k)
        self.store.set_password.side_effect = lambda s, k, v: self.data.update({k: v})
        self.enterContext(patch.object(auth, "_keychain", return_value=self.store))
        self.post = self.enterContext(patch.object(auth.httpx, "post", side_effect=self.respond))
        listener = self.enterContext(patch.object(auth, "_Listener"))
        listener.return_value.__enter__.return_value.server_address = ("127.0.0.1", 50800)
        self.enterContext(patch.object(auth, "_wait", return_value="sample"))
        self.browser = self.enterContext(patch.object(auth.webbrowser, "open", return_value=True))
        self.registered = {}
        self.count = 0

    def respond(self, url, *, json=None, data=None, **options):
        server = url.rsplit("/", 1)[0] + "/mcp"
        reply = Mock()
        if url.endswith("/register"):
            self.assertEqual(json["token_endpoint_auth_method"], "none")
            self.assertNotIn(server, self.registered)
            self.registered[server] = json["redirect_uris"][0]
            reply.json.return_value = {"client_id": server, **json}
            return reply
        self.assertEqual(data["client_id"], server)
        if url.endswith("/revoke"):
            self.assertEqual(data["token"], f"refresh{self.count}")
            return reply
        if data["grant_type"] == "authorization_code":
            query = parse_qs(urlsplit(self.browser.call_args.args[0]).query)
            self.assertEqual(query["redirect_uri"], [self.registered[server]])
            self.assertEqual(data["redirect_uri"], self.registered[server])
            self.assertEqual(query["resource"], [server])
            digest = hashlib.sha256(data["code_verifier"].encode()).digest()
            self.assertEqual(query["code_challenge"], [base64.urlsafe_b64encode(digest).decode().rstrip("=")])
            self.assertEqual(query["code_challenge_method"], ["S256"])
        else:
            self.assertEqual(data["refresh_token"], f"refresh{self.count}")
        self.count += 1
        reply.json.return_value = dict(access_token=f"access{self.count}", token_type="Bearer",
                                       refresh_token=f"refresh{self.count}", expires_in=3600)
        return reply

    def test_callback(self):
        for path in ("/callback?code=x", "/callback?state=bad&code=x",
                     "/callback?state=s&state=q&code=x", "/wrong?state=s&code=x",
                     "/callback?state=s&code=x&code=y"):
            self.assertIsNone(auth._callback(path, "s"))
        self.assertEqual(auth._callback("/callback?state=s&code=x", "s"), "x")

    def test_login_refresh_and_logout(self):
        auth.login(A)
        self.assertEqual(auth.credentials(), (A, "access1"))
        self.assertEqual(auth.credentials(True), (A, "access2"))
        auth.logout()
        self.assertTrue(self.post.call_args.args[0].endswith("/revoke"))
        self.assertNotIn("refresh2", repr(self.data))
        with self.assertRaises(auth.AuthError):
            auth.credentials()
        auth.login(A)
        self.assertEqual(auth.credentials(), (A, "access3"))

    def test_expired_concurrent(self):
        with patch.object(auth.time, "time", return_value=0):
            auth.login(A)
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(list(pool.map(lambda _: auth.credentials(), range(4))), [(A, "access2")] * 4)

    def test_isolation_and_failed_revocation(self):
        auth.login(A)
        auth.login(B)
        self.assertEqual(auth.credentials(), (B, "access2"))
        self.post.side_effect = OSError("marker")
        with self.assertRaisesRegex(auth.AuthError, "^Grant revocation failed$"):
            auth.logout()
        self.assertNotIn("refresh2", repr(self.data))
        self.assertIn("refresh1", repr(self.data))

    def test_no_fallback(self):
        self.store.get_password.side_effect = OSError("marker")
        with self.assertRaises(auth.AuthError) as error:
            auth.login(A)
        self.assertNotIn("marker", str(error.exception))
        self.post.assert_not_called()

    def test_invalid_server(self):
        for url in ("http://a.example/mcp", A + "?x", "https://user@a.example/mcp", A + "/mcp"):
            with self.assertRaises(auth.AuthError):
                auth.login(url)
        self.post.assert_not_called()

    def test_relogin_revokes_previous_grant(self):
        auth.login(A)
        auth.login(A)
        self.assertEqual([c.args[0].split('/')[-1] for c in self.post.call_args_list],
                         ['register', 'token', 'revoke', 'token'])

    def test_refresh_pins_server_and_rejected_token(self):
        auth.login(A)
        server, token, generation = auth.session()
        self.assertEqual(auth.renew(server, token, generation), 'access2')
        self.assertEqual(auth.renew(server, token, generation), 'access2')
        auth.login(A)
        with self.assertRaises(auth.AuthError):
            auth.renew(server, token, generation)
        auth.login(B)
        with self.assertRaises(auth.AuthError):
            auth.renew(server, token, generation)
