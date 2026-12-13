import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch,MagicMock
from app.apple_transport import AppleAdapter,configure_session
from app.engine.config import Config
from app.engine.online import connect

class TransportTests(unittest.TestCase):
    def test_requests_get_finite_timeouts(self):
        adapter=AppleAdapter()
        response=MagicMock(status_code=200)
        with patch('requests.adapters.HTTPAdapter.send',return_value=response) as send:
            self.assertIs(adapter.send(MagicMock(url='https://setup.icloud.com/review'),timeout=None,verify=True),response)
            self.assertEqual(send.call_args.kwargs['timeout'],(10,30))
            self.assertTrue(send.call_args.kwargs['verify'])
    def test_client_tls_keeps_certificate_validation(self):
        import ssl
        context=AppleAdapter().poolmanager.connection_pool_kw['ssl_context']
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode,ssl.CERT_REQUIRED)
        self.assertEqual(context.minimum_version,ssl.TLSVersion.TLSv1_2)
        self.assertEqual(context.maximum_version,ssl.TLSVersion.TLSv1_2)
    def test_restoring_session_does_not_query_password_keyring(self):
        with tempfile.TemporaryDirectory() as td:
            api=MagicMock();api.requires_2fa=False
            with patch('pyicloud.PyiCloudService',return_value=api) as service:
                self.assertIs(connect(Config('test-only',Path(td),None)),api)
                self.assertFalse(service.call_args.kwargs['authenticate'])
                self.assertTrue(service.call_args.kwargs['verify'])
                api.authenticate.assert_called_once()
                api.session.mount.assert_called_once()
