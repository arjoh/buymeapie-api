from typing import Annotated

from buymeapy import Credentials, UpstreamError
from buymeapy.aio import Client as BuyMeAPieClient
from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from pydantic import BaseModel, Field, SecretStr, StringConstraints

from .auth import Identity
from .storage import AccountStore

Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=250)
]


class AccountInput(BaseModel):
    username: Name
    pin: SecretStr = Field(min_length=1, max_length=128)


class AccountLinks:
    def __init__(self, store: AccountStore, upstream: BuyMeAPieClient):
        self.store = store
        self.upstream = upstream

    async def get(self, identity: Identity) -> Credentials | None:
        try:
            return await self.store.get(identity)
        except InvalidToken:
            raise HTTPException(
                500, "Stored credentials cannot be decrypted"
            ) from None

    async def save(self, identity: Identity, payload: AccountInput) -> None:
        account = Credentials(payload.username, payload.pin.get_secret_value())
        if not await self.upstream.credentials_are_valid(account):
            raise UpstreamError(
                422, "Buy Me a Pie rejected the account credentials"
            )
        await self.store.save(identity, account)

    async def remove(self, identity: Identity) -> None:
        await self.store.remove(identity)
