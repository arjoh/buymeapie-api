import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import time

from cryptography.fernet import Fernet
from starlette.concurrency import run_in_threadpool

from .auth import Identity


@dataclass(frozen=True, repr=False)
class Credentials:
    username: str
    pin: str


class AccountStore:
    def __init__(self, path: Path, key: bytes):
        self.path = path
        self.cipher = Fernet(key)

    # Run each SQLite operation, including its whole transaction, on one worker.
    async def initialize(self) -> None:
        await run_in_threadpool(self._initialize)

    async def save_test_token(
        self, token_id: str, token: str, expires_at: int
    ) -> None:
        await run_in_threadpool(
            self._save_test_token, token_id, token, expires_at
        )

    async def get_test_token(self, token_id: str) -> str | None:
        return await run_in_threadpool(self._get_test_token, token_id)

    async def remove_test_token(self, token_id: str) -> None:
        await run_in_threadpool(self._remove_test_token, token_id)

    async def save(self, identity: Identity, credentials: Credentials) -> None:
        await run_in_threadpool(self._save, identity, credentials)

    async def get(self, identity: Identity) -> Credentials | None:
        return await run_in_threadpool(self._get, identity)

    async def remove(self, identity: Identity) -> None:
        await run_in_threadpool(self._remove, identity)

    @contextmanager
    def _connect(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as connection:
            with connection:
                yield connection

    def _initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS accounts (
                    issuer TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    username BLOB NOT NULL,
                    pin BLOB NOT NULL,
                    PRIMARY KEY (issuer, subject)
                )
                """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS browser_test_tokens (
                    id TEXT PRIMARY KEY,
                    token BLOB NOT NULL,
                    expires_at INTEGER NOT NULL
                )
                """)

    def _save_test_token(
        self, token_id: str, token: str, expires_at: int
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM browser_test_tokens WHERE expires_at <= ?",
                (int(time()),),
            )
            connection.execute(
                "INSERT INTO browser_test_tokens VALUES (?, ?, ?)",
                (token_id, self.cipher.encrypt(token.encode()), expires_at),
            )

    def _get_test_token(self, token_id: str) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT token FROM browser_test_tokens WHERE id = ? AND expires_at > ?",
                (token_id, int(time())),
            ).fetchone()
        return self.cipher.decrypt(row[0]).decode() if row else None

    def _remove_test_token(self, token_id: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM browser_test_tokens WHERE id = ?", (token_id,)
            )

    def _save(self, identity: Identity, credentials: Credentials) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO accounts (issuer, subject, username, pin)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (issuer, subject) DO UPDATE SET
                    username = excluded.username,
                    pin = excluded.pin
                """,
                (
                    identity.issuer,
                    identity.subject,
                    self.cipher.encrypt(credentials.username.encode()),
                    self.cipher.encrypt(credentials.pin.encode()),
                ),
            )

    def _get(self, identity: Identity) -> Credentials | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT username, pin FROM accounts WHERE issuer = ? AND subject = ?",
                (identity.issuer, identity.subject),
            ).fetchone()
        if row is None:
            return None
        username, pin = row
        return Credentials(
            self.cipher.decrypt(username).decode(),
            self.cipher.decrypt(pin).decode(),
        )

    def _remove(self, identity: Identity) -> None:
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM accounts WHERE issuer = ? AND subject = ?",
                (identity.issuer, identity.subject),
            )
