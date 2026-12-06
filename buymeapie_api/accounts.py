from typing import Annotated

from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from pydantic import BaseModel, Field, SecretStr, StringConstraints
from starlette.concurrency import run_in_threadpool

from .auth import Identity
from .storage import AccountStore, Credentials
from .upstream import BuyMeAPie

Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=250)
]


class AccountInput(BaseModel):
    username: Name
    pin: SecretStr = Field(min_length=1, max_length=128)


class AccountLinks:
    def __init__(self, store: AccountStore, upstream: BuyMeAPie):
        self.store = store
        self.upstream = upstream

    def get(self, identity: Identity) -> Credentials | None:
        try:
            return self.store.get(identity)
        except InvalidToken:
            raise HTTPException(
                500, "Stored credentials cannot be decrypted"
            ) from None

    async def save(self, identity: Identity, payload: AccountInput) -> None:
        account = Credentials(payload.username, payload.pin.get_secret_value())
        await self.upstream.lists(account, verify_login=True)
        await run_in_threadpool(self.store.save, identity, account)

    def remove(self, identity: Identity) -> None:
        self.store.remove(identity)
