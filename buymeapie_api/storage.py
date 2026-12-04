import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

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

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as connection:
            with connection:
                yield connection

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS accounts (
                    issuer TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    username BLOB NOT NULL,
                    pin BLOB NOT NULL,
                    PRIMARY KEY (issuer, subject)
                )
                """)

    def save(self, identity: Identity, credentials: Credentials) -> None:
        with self.connect() as connection:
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

    def get(self, identity: Identity) -> Credentials | None:
        with self.connect() as connection:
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

    def remove(self, identity: Identity) -> None:
        with self.connect() as connection:
            connection.execute(
                "DELETE FROM accounts WHERE issuer = ? AND subject = ?",
                (identity.issuer, identity.subject),
            )
