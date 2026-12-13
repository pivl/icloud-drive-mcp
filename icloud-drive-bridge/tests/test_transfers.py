import io
import os
import tempfile
import unittest
from pathlib import Path
from app.engine.transfers import Exchange

class ExchangeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)/'exchange'
        self.x=Exchange(self.root,max_file=16,quota=32,max_files=2)
    def tearDown(self):
        self.x.close()
        self.tmp.cleanup()
    def test_roundtrip(self):
        self.x.write('hello.txt',io.BytesIO(b'hello'),False)
        with self.x.open('hello.txt') as f:
            self.assertEqual(f.read(),b'hello')
        with self.assertRaises(FileExistsError):self.x.write('hello.txt',io.BytesIO(b'new'),False)
    def test_reject_unsafe_paths(self):
        for name in ['../secret','/data/options.json','foo/bar','foo\\bar','.hidden','..','']:
            with self.subTest(name=name),self.assertRaises((ValueError,PermissionError)):
                self.x.write(name,io.BytesIO(b'bad'),True)
    def test_symlink_and_hardlink_cannot_escape(self):
        secret=Path(self.tmp.name)/'secret';secret.write_bytes(b'private')
        (self.root/'sym').symlink_to(secret)
        os.link(secret,self.root/'hard')
        for name in ['sym','hard']:
            with self.subTest(name=name),self.assertRaises((OSError,ValueError)):
                with self.x.open(name):pass
            with self.subTest(name=name),self.assertRaises((OSError,ValueError)):
                self.x.write(name,io.BytesIO(b'changed'),True)
        self.assertEqual(secret.read_bytes(),b'private')
    def test_size_limits_and_atomic_failure(self):
        self.x.write('a',io.BytesIO(b'original'),False)
        with self.assertRaises(ValueError):self.x.write('a',io.BytesIO(b'x'*17),True)
        self.assertEqual((self.root/'a').read_bytes(),b'original')
        self.assertEqual(sorted(p.name for p in self.root.iterdir()),['a'])
    def test_count_quota(self):
        self.x.write('a',io.BytesIO(b'x'),False)
        self.x.write('b',io.BytesIO(b'x'),False)
        with self.assertRaises(ValueError):self.x.write('c',io.BytesIO(b'x'),False)

    def test_interrupted_stream_leaves_no_partial_file(self):
        class Interrupted:
            def read(self,n):raise OSError('simulated disconnect')
        with self.assertRaises(OSError):self.x.write('broken',Interrupted(),False)
        self.assertEqual(list(self.root.iterdir()),[])
