from dataclasses import dataclass
from pathlib import Path
from time import time

import aiosqlite
from cryptography.fernet import Fernet

from .auth import Identity


@dataclass(frozen=True, repr=False)
class Credentials:
    username: str
    pin: str


class AccountStore:
    def __init__(self, path: Path, key: bytes):
        self.path = path
        self.cipher = Fernet(key)

    async def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.path) as connection:
            await connection.execute("""
                CREATE TABLE IF NOT EXISTS accounts (
                    issuer TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    username BLOB NOT NULL,
                    pin BLOB NOT NULL,
                    PRIMARY KEY (issuer, subject)
                )
                """)
            await connection.execute("""
                CREATE TABLE IF NOT EXISTS browser_test_tokens (
                    id TEXT PRIMARY KEY,
                    token BLOB NOT NULL,
                    expires_at INTEGER NOT NULL
                )
                """)
            await connection.commit()

    async def save_test_token(
        self, token_id: str, token: str, expires_at: int
    ) -> None:
        async with aiosqlite.connect(self.path) as connection:
            await connection.execute(
                "DELETE FROM browser_test_tokens WHERE expires_at <= ?",
                (int(time()),),
            )
            await connection.execute(
                "INSERT INTO browser_test_tokens VALUES (?, ?, ?)",
                (token_id, self.cipher.encrypt(token.encode()), expires_at),
            )
            await connection.commit()

    async def get_test_token(self, token_id: str) -> str | None:
        async with aiosqlite.connect(self.path) as connection:
            async with connection.execute(
                "SELECT token FROM browser_test_tokens WHERE id = ? AND expires_at > ?",
                (token_id, int(time())),
            ) as cursor:
                row = await cursor.fetchone()
        return self.cipher.decrypt(row[0]).decode() if row else None

    async def remove_test_token(self, token_id: str) -> None:
        async with aiosqlite.connect(self.path) as connection:
            await connection.execute(
                "DELETE FROM browser_test_tokens WHERE id = ?", (token_id,)
            )
            await connection.commit()

    async def save(self, identity: Identity, credentials: Credentials) -> None:
        async with aiosqlite.connect(self.path) as connection:
            await connection.execute(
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
            await connection.commit()

    async def get(self, identity: Identity) -> Credentials | None:
        async with aiosqlite.connect(self.path) as connection:
            async with connection.execute(
                "SELECT username, pin FROM accounts WHERE issuer = ? AND subject = ?",
                (identity.issuer, identity.subject),
            ) as cursor:
                row = await cursor.fetchone()
        if row is None:
            return None
        username, pin = row
        return Credentials(
            self.cipher.decrypt(username).decode(),
            self.cipher.decrypt(pin).decode(),
        )

    async def remove(self, identity: Identity) -> None:
        async with aiosqlite.connect(self.path) as connection:
            await connection.execute(
                "DELETE FROM accounts WHERE issuer = ? AND subject = ?",
                (identity.issuer, identity.subject),
            )
            await connection.commit()
