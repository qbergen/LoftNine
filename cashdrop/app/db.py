import hashlib
import secrets
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, code_hash TEXT NOT NULL UNIQUE,
  is_owner INTEGER NOT NULL DEFAULT 0, lat REAL, lng REAL, located_at REAL, phone TEXT
);
CREATE TABLE IF NOT EXISTS push_subs (
  endpoint TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  p256dh TEXT NOT NULL, auth TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS accounts (
  username TEXT PRIMARY KEY, area TEXT NOT NULL DEFAULT '', checked_at REAL, error TEXT
);
CREATE TABLE IF NOT EXISTS drops (
  id INTEGER PRIMARY KEY, media_id TEXT UNIQUE, username TEXT, submitted_by INTEGER REFERENCES users(id) ON DELETE CASCADE,
  permalink TEXT, caption TEXT NOT NULL DEFAULT '', area TEXT NOT NULL DEFAULT '',
  posted_at REAL, detected_at REAL NOT NULL, alerted_at REAL,
  status TEXT NOT NULL, place TEXT, address TEXT, lat REAL, lng REAL,
  confidence TEXT, spot TEXT, clues TEXT, note TEXT
);
"""
# Drop status: 'analyzing' | 'located' | 'unlocated' | 'not_a_drop' | 'old' | 'failed'


def hash_code(code: str) -> str:
    return hashlib.sha256(code.strip().encode()).hexdigest()


class DB:
    def __init__(self, path):
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(SCHEMA)

    def all(self, sql, *args) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args)]

    def one(self, sql, *args) -> dict | None:
        rows = self.all(sql, *args)
        return rows[0] if rows else None

    def run(self, sql, *args) -> sqlite3.Cursor:
        with self._lock, self._conn:
            return self._conn.execute(sql, args)

    # --- people ---
    def add_user(self, name: str, is_owner=False, code: str | None = None) -> str:
        code = code or secrets.token_urlsafe(12)
        self.run("INSERT INTO users(name, code_hash, is_owner) VALUES(?,?,?)", name, hash_code(code), int(is_owner))
        return code

    def user_by_code(self, code: str) -> dict | None:
        return self.one("SELECT * FROM users WHERE code_hash=?", hash_code(code))

    # --- drops ---
    def add_drop(self, **fields) -> int | None:
        """Insert a drop; returns None if this Instagram post was already recorded."""
        fields.setdefault("detected_at", time.time())
        cols = ",".join(fields)
        cur = self.run(
            f"INSERT OR IGNORE INTO drops({cols}) VALUES({','.join('?' * len(fields))})", *fields.values()
        )
        return cur.lastrowid if cur.rowcount else None

    def update_drop(self, drop_id: int, **fields) -> dict:
        self.run(f"UPDATE drops SET {','.join(f'{k}=?' for k in fields)} WHERE id=?", *fields.values(), drop_id)
        return self.one("SELECT * FROM drops WHERE id=?", drop_id)
