import os
from contextlib import asynccontextmanager
from pathlib import Path as FilePath
from typing import Annotated

from buymeapy import ID_PATTERN, Credentials, Item, ShoppingList, UpstreamError
from buymeapy.aio import Client as BuyMeAPieClient
from fastapi import Depends, FastAPI, HTTPException, Path, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from .accounts import AccountInput, AccountLinks, Name
from .auth import Identity, TokenValidator
from .connect import ConnectSettings, add_connect_page
from .storage import AccountStore

READ = "lists:read"
WRITE = "lists:write"
ResourceId = Annotated[str, Path(pattern=ID_PATTERN)]
bearer = HTTPBearer(auto_error=False)


class AccountStatus(BaseModel):
    linked: bool


class NewList(BaseModel):
    name: Name


class NewItem(BaseModel):
    name: Name
    amount: str = Field(default="", max_length=100)


class ReplacementItem(NewItem):
    purchased: bool


def create_app(
    validator: TokenValidator | None = None,
    store: AccountStore | None = None,
    upstream: BuyMeAPieClient | None = None,
) -> FastAPI:
    if validator is None:
        issuer = os.environ["OIDC_ISSUER"]
        validator = TokenValidator(
            issuer,
            os.environ["OIDC_AUDIENCE"],
            os.getenv("OIDC_JWKS_URL")
            or f"{issuer.rstrip('/')}/.well-known/jwks.json",
        )
    if store is None:
        key_path = FilePath(
            os.getenv("CREDENTIAL_KEY_FILE", "/run/secrets/credential_key")
        )
        store = AccountStore(
            FilePath(os.getenv("DATABASE_PATH", "/data/accounts.sqlite3")),
            key_path.read_bytes().strip(),
        )
    upstream = upstream or BuyMeAPieClient()
    accounts = AccountLinks(store, upstream)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await store.initialize()
        yield

    app = FastAPI(title="Buy Me a Pie API", version="0.2.1", lifespan=lifespan)
    if connect := ConnectSettings.from_env():
        add_connect_page(app, accounts, connect, validator, bearer.scheme_name)

    # Validation errors must not echo input fields or invalid PINs.
    @app.exception_handler(RequestValidationError)
    async def bad_input(_: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content={
                "detail": [
                    {"loc": error["loc"], "type": error["type"]}
                    for error in exc.errors()
                ]
            },
        )

    @app.exception_handler(UpstreamError)
    async def upstream_error(_: Request, exc: UpstreamError):
        return JSONResponse(
            status_code=exc.status_code, content={"detail": exc.detail}
        )

    def require(permission: str):
        async def identity(
            auth: Annotated[
                HTTPAuthorizationCredentials | None, Depends(bearer)
            ],
        ) -> Identity:
            if auth is None:
                raise HTTPException(
                    401,
                    "Access token required",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            return await validator.validate(auth.credentials, permission)

        return identity

    can_read = require(READ)
    can_write = require(WRITE)

    async def linked_account(identity: Identity) -> Credentials:
        account = await accounts.get(identity)
        if account is None:
            raise HTTPException(409, "Connect a Buy Me a Pie account first")
        return account

    @app.get("/healthz", include_in_schema=False)
    async def health():
        return {"status": "ok"}

    @app.get("/account", response_model=AccountStatus)
    async def account_status(identity: Identity = Depends(can_read)):
        return AccountStatus(linked=await accounts.get(identity) is not None)

    @app.put("/account", response_model=AccountStatus)
    async def link_account(
        payload: AccountInput, identity: Identity = Depends(can_write)
    ):
        await accounts.save(identity, payload)
        return AccountStatus(linked=True)

    @app.delete("/account", status_code=204)
    async def unlink_account(identity: Identity = Depends(can_write)):
        await accounts.remove(identity)
        return Response(status_code=204)

    @app.get("/lists", response_model=list[ShoppingList])
    async def get_lists(identity: Identity = Depends(can_read)):
        account = await linked_account(identity)
        return await upstream.lists(account)

    @app.post("/lists", response_model=ShoppingList, status_code=201)
    async def create_list(
        payload: NewList, identity: Identity = Depends(can_write)
    ):
        account = await linked_account(identity)
        return await upstream.create_list(account, payload.name)

    @app.delete("/lists/{list_id}", status_code=204)
    async def delete_list(
        list_id: ResourceId, identity: Identity = Depends(can_write)
    ):
        account = await linked_account(identity)
        await upstream.delete_list(account, list_id)
        return Response(status_code=204)

    @app.get("/lists/{list_id}/items", response_model=list[Item])
    async def get_items(
        list_id: ResourceId, identity: Identity = Depends(can_read)
    ):
        account = await linked_account(identity)
        return await upstream.items(account, list_id)

    @app.post("/lists/{list_id}/items", response_model=Item, status_code=201)
    async def add_item(
        list_id: ResourceId,
        payload: NewItem,
        identity: Identity = Depends(can_write),
    ):
        account = await linked_account(identity)
        return await upstream.add_item(
            account,
            list_id,
            payload.name,
            payload.amount,
        )

    @app.put("/lists/{list_id}/items/{item_id}", status_code=204)
    async def replace_item(
        list_id: ResourceId,
        item_id: ResourceId,
        payload: ReplacementItem,
        identity: Identity = Depends(can_write),
    ):
        account = await linked_account(identity)
        await upstream.replace_item(
            account,
            list_id,
            item_id,
            payload.name,
            payload.amount,
            payload.purchased,
        )
        return Response(status_code=204)

    @app.delete("/lists/{list_id}/items/{item_id}", status_code=204)
    async def delete_item(
        list_id: ResourceId,
        item_id: ResourceId,
        identity: Identity = Depends(can_write),
    ):
        account = await linked_account(identity)
        await upstream.delete_item(account, list_id, item_id)
        return Response(status_code=204)

    return app
