"""Private, transactional OAuth storage. Failure to persist is a failed operation."""
from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path


class AuthStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.chmod(path.parent, 0o700)
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.fchmod(fd, 0o600)
        os.close(fd)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA foreign_keys=ON')
        self.db.execute('PRAGMA secure_delete=ON')
        self.db.execute('PRAGMA journal_mode=DELETE')
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS clients (
            id TEXT PRIMARY KEY, data TEXT NOT NULL, approved INTEGER NOT NULL DEFAULT 0,
            created REAL NOT NULL, expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS grants (
            id TEXT PRIMARY KEY, client TEXT NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
            created REAL NOT NULL, last_used REAL, revoked REAL);
        CREATE TABLE IF NOT EXISTS tokens (
            digest TEXT PRIMARY KEY, kind TEXT NOT NULL, client TEXT NOT NULL,
            grant_id TEXT NOT NULL REFERENCES grants(id) ON DELETE CASCADE,
            data TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL, last_used REAL);
        CREATE TABLE IF NOT EXISTS pending (
            digest TEXT PRIMARY KEY, kind TEXT NOT NULL, data TEXT NOT NULL, expires REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS tokens_grant ON tokens(grant_id);
        ''')

    @contextmanager
    def transaction(self):
        with self.lock:
            self.db.execute('BEGIN IMMEDIATE')
            try:
                yield self.db
                self.db.execute('COMMIT')
            except BaseException:
                self.db.execute('ROLLBACK')
                raise

    def close(self):
        self.db.close()
