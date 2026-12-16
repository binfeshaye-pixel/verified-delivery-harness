"""Small thread-safe key/value store on SQLite (stdlib only).

Namespaces keep orders, deliveries, ticket decisions, approvals and events apart.
Everything that must survive a restart (idempotency!) lives here.
"""
import json
import os
import sqlite3
import threading
import time


class Store:
    def __init__(self, path):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS kv (ns TEXT, k TEXT, v TEXT, ts REAL, PRIMARY KEY (ns, k))"
        )

    def get(self, ns, k, default=None):
        with self._lock:
            row = self._db.execute("SELECT v FROM kv WHERE ns=? AND k=?", (ns, k)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, ns, k, v):
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO kv (ns, k, v, ts) VALUES (?, ?, ?, ?)",
                (ns, k, json.dumps(v, default=str), time.time()),
            )

    def put_if_absent(self, ns, k, v):
        """Atomically insert; returns (inserted, current_value)."""
        with self._lock:
            row = self._db.execute("SELECT v FROM kv WHERE ns=? AND k=?", (ns, k)).fetchone()
            if row:
                return False, json.loads(row[0])
            self._db.execute(
                "INSERT INTO kv (ns, k, v, ts) VALUES (?, ?, ?, ?)",
                (ns, k, json.dumps(v, default=str), time.time()),
            )
            return True, v

    def delete(self, ns, k):
        with self._lock:
            self._db.execute("DELETE FROM kv WHERE ns=? AND k=?", (ns, k))

    def items(self, ns):
        with self._lock:
            rows = self._db.execute("SELECT k, v FROM kv WHERE ns=? ORDER BY ts", (ns,)).fetchall()
        return [(k, json.loads(v)) for k, v in rows]

    def lock(self):
        return self._lock

    def named_lock(self, name):
        """A re-entrant lock per name, shared by everything that uses this store (every version of an app)."""
        with self._lock:
            locks = self.__dict__.setdefault("_named_locks", {})
            return locks.setdefault(name, threading.RLock())


class MemoryStore(Store):
    """Same API, in memory. Used by the holdout checks."""

    def __init__(self):
        self._lock = threading.RLock()
        self._db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS kv (ns TEXT, k TEXT, v TEXT, ts REAL, PRIMARY KEY (ns, k))"
        )
