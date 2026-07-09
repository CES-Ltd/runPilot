"""Authentication — local user accounts with bcrypt + session tokens."""

from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import bcrypt

from runpilot.config.schema import Role

_DUMMY_HASH = bcrypt.hashpw(b"dummy", bcrypt.gensalt())


@dataclass
class User:
    id: int
    username: str
    role: Role
    created_at: str
    last_login: str | None = None


_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'viewer',
    created_at TEXT NOT NULL,
    last_login TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at);
"""


class AuthDB:
    def __init__(
        self, db_path: str | Path = "data/auth.db", session_ttl_s: int = 3600
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.session_ttl_s = session_ttl_s
        self._conn: sqlite3.Connection | None = None

    def connect(self) -> None:
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()
        os.chmod(self.db_path, 0o600)

    @property
    def conn(self) -> sqlite3.Connection:
        if not self._conn:
            self.connect()
        assert self._conn is not None
        return self._conn

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    @staticmethod
    def _validate_password(password: str) -> None:
        if len(password) < 12:
            raise ValueError("Password must be at least 12 characters")

    def create_user(
        self, username: str, password: str, role: Role = Role.viewer
    ) -> User:
        self._validate_password(password)
        pw_hash = bcrypt.hashpw(
            password.encode(), bcrypt.gensalt()
        ).decode()
        now = datetime.now(timezone.utc).isoformat()
        cur = self.conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at) "
            "VALUES (?, ?, ?, ?)",
            (username, pw_hash, role.value, now),
        )
        self.conn.commit()
        return User(
            id=cur.lastrowid or 0,
            username=username,
            role=role,
            created_at=now,
        )

    def authenticate(
        self, username: str, password: str
    ) -> User | None:
        row = self.conn.execute(
            "SELECT * FROM users WHERE username = ?", (username,)
        ).fetchone()
        if not row:
            bcrypt.checkpw(password.encode(), _DUMMY_HASH)
            return None
        if not bcrypt.checkpw(password.encode(), row["password_hash"].encode()):
            return None
        now = datetime.now(timezone.utc).isoformat()
        self.conn.execute(
            "UPDATE users SET last_login = ? WHERE id = ?",
            (now, row["id"]),
        )
        self.conn.commit()
        return User(
            id=row["id"],
            username=row["username"],
            role=Role(row["role"]),
            created_at=row["created_at"],
            last_login=now,
        )

    def get_user(self, user_id: int) -> User | None:
        row = self.conn.execute(
            "SELECT * FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if not row:
            return None
        return User(
            id=row["id"],
            username=row["username"],
            role=Role(row["role"]),
            created_at=row["created_at"],
            last_login=row["last_login"],
        )

    def list_users(self) -> list[User]:
        rows = self.conn.execute("SELECT * FROM users").fetchall()
        return [
            User(
                id=r["id"],
                username=r["username"],
                role=Role(r["role"]),
                created_at=r["created_at"],
                last_login=r["last_login"],
            )
            for r in rows
        ]

    def delete_user(self, user_id: int) -> None:
        self.conn.execute(
            "DELETE FROM sessions WHERE user_id = ?", (user_id,)
        )
        self.conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        self.conn.commit()

    @staticmethod
    def _hash_token(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def create_session(self, user_id: int) -> str:
        token = secrets.token_urlsafe(32)
        now = datetime.now(timezone.utc)
        expires = now + timedelta(seconds=self.session_ttl_s)
        self.conn.execute(
            "INSERT INTO sessions (token, user_id, created_at, expires_at) "
            "VALUES (?, ?, ?, ?)",
            (self._hash_token(token), user_id, now.isoformat(), expires.isoformat()),
        )
        self.conn.commit()
        return token

    def validate_session(self, token: str) -> User | None:
        token_hash = self._hash_token(token)
        row = self.conn.execute(
            "SELECT * FROM sessions WHERE token = ?", (token_hash,)
        ).fetchone()
        if not row:
            return None
        now = datetime.now(timezone.utc).isoformat()
        if row["expires_at"] < now:
            self.conn.execute(
                "DELETE FROM sessions WHERE token = ?", (token_hash,)
            )
            self.conn.commit()
            return None
        return self.get_user(row["user_id"])

    def expire_session(self, token: str) -> None:
        self.conn.execute(
            "DELETE FROM sessions WHERE token = ?", (self._hash_token(token),)
        )
        self.conn.commit()

    def set_password(self, user_id: int, new_password: str) -> None:
        self._validate_password(new_password)
        pw_hash = bcrypt.hashpw(new_password.encode(), bcrypt.gensalt()).decode()
        self.conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (pw_hash, user_id),
        )
        self.conn.commit()
        self.invalidate_user_sessions(user_id)

    def set_role(self, user_id: int, role: Role) -> None:
        self.conn.execute(
            "UPDATE users SET role = ? WHERE id = ?", (role.value, user_id)
        )
        self.conn.commit()
        self.invalidate_user_sessions(user_id)

    def invalidate_user_sessions(self, user_id: int) -> None:
        self.conn.execute(
            "DELETE FROM sessions WHERE user_id = ?", (user_id,)
        )
        self.conn.commit()

    def purge_expired(self) -> int:
        now = datetime.now(timezone.utc).isoformat()
        cur = self.conn.execute(
            "DELETE FROM sessions WHERE expires_at < ?", (now,)
        )
        self.conn.commit()
        return cur.rowcount

    def init_default_admin(self) -> str | None:
        existing = self.conn.execute(
            "SELECT id FROM users WHERE username = 'admin'"
        ).fetchone()
        if existing:
            return None
        password = os.environ.get("RUNPILOT_ADMIN_PASSWORD")
        generated = False
        if not password:
            password = secrets.token_urlsafe(16)
            generated = True
        self.create_user("admin", password, Role.admin)
        if generated:
            return password
        return None
