import json
import tempfile
import unittest
from pathlib import Path
from app.bootstrap import revoke_legacy

class MigrationTests(unittest.TestCase):
    def test_legacy_credentials_are_invalidated_not_migrated(self):
        with tempfile.TemporaryDirectory() as td:
            data=Path(td)
            session=data/'session';session.mkdir();(session/'apple_id').write_text('test-only')
            (data/'oauth-state.json').write_text(json.dumps({'access_tokens':{'old-access':{}},'refresh_tokens':{'old-refresh':{}}}))
            (data/'oauth-state.tmp').write_text('old-private-state')
            self.assertEqual(revoke_legacy(data),2)
            self.assertFalse((data/'oauth-state.json').exists())
            self.assertFalse((data/'oauth-state.tmp').exists())
            self.assertEqual((session/'apple_id').read_text(),'test-only')
            self.assertEqual(revoke_legacy(data),0)

    def test_corrupt_legacy_state_is_also_invalidated(self):
        with tempfile.TemporaryDirectory() as td:
            data=Path(td)
            (data/'oauth-state.json').write_text('not-json')
            revoke_legacy(data)
            self.assertFalse((data/'oauth-state.json').exists())
