"""State in one SQLite file: compare-and-swap like DynamoDB, and it survives a restart."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from ...core.kernel.ports.state_store import Conflict


class SqliteStateStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._db()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, body TEXT NOT NULL, version INTEGER NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS counter (n INTEGER NOT NULL)")
            if not db.execute("SELECT n FROM counter").fetchone():
                db.execute("INSERT INTO counter VALUES (0)")

    def _db(self):
        return sqlite3.connect(self.path, timeout=20, isolation_level="IMMEDIATE")

    def get(self, key):
        with closing(self._db()) as db:
            hit = db.execute("SELECT body, version FROM state WHERE key = ?", (key,)).fetchone()
        return (json.loads(hit[0]), hit[1]) if hit else (None, None)

    def put(self, key, obj, version):
        with closing(self._db()) as db, db:
            db.execute("UPDATE counter SET n = n + 1")          # a version is never used twice, not even after a delete
            new = db.execute("SELECT n FROM counter").fetchone()[0]
            if version is None:
                done = db.execute("INSERT OR IGNORE INTO state VALUES (?, ?, ?)", (key, json.dumps(obj), new)).rowcount
            else:
                done = db.execute("UPDATE state SET body = ?, version = ? WHERE key = ? AND version = ?", (json.dumps(obj), new, key, version)).rowcount
            if not done:
                raise Conflict(key)
        return new

    def delete(self, key, version):
        with closing(self._db()) as db, db:
            if version is None:
                if db.execute("SELECT 1 FROM state WHERE key = ?", (key,)).fetchone():
                    raise Conflict(key)
            elif not db.execute("DELETE FROM state WHERE key = ? AND version = ?", (key, version)).rowcount:
                raise Conflict(key)

    def scan(self, prefix):
        with closing(self._db()) as db:
            rows = db.execute("SELECT key, body FROM state WHERE substr(key, 1, ?) = ? ORDER BY key", (len(prefix), prefix)).fetchall()
        return {k: json.loads(b) for k, b in rows}
