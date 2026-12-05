import os
from contextlib import asynccontextmanager
from pathlib import Path as FilePath
from typing import Annotated

from cryptography.fernet import InvalidToken
from fastapi import Depends, FastAPI, HTTPException, Path, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, SecretStr, StringConstraints

from .auth import Identity, TokenValidator
from .storage import AccountStore, Credentials
from .upstream import ID_PATTERN, BuyMeAPie, Item, ShoppingList, UpstreamError

READ = "lists:read"
WRITE = "lists:write"
ResourceId = Annotated[str, Path(pattern=ID_PATTERN)]
Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=250)
]
bearer = HTTPBearer(auto_error=False)


class AccountInput(BaseModel):
    username: Name
    pin: SecretStr = Field(min_length=1, max_length=128)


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
    upstream: BuyMeAPie | None = None,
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
    upstream = upstream or BuyMeAPie()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        store.initialize()
        yield

    app = FastAPI(title="Buy Me a Pie API", version="0.1.0", lifespan=lifespan)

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
        def identity(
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
            return validator.validate(auth.credentials, permission)

        return identity

    can_read = require(READ)
    can_write = require(WRITE)

    def load_account(identity: Identity) -> Credentials | None:
        try:
            return store.get(identity)
        except InvalidToken:
            raise HTTPException(
                500, "Stored credentials cannot be decrypted"
            ) from None

    def linked_account(identity: Identity) -> Credentials:
        account = load_account(identity)
        if account is None:
            raise HTTPException(409, "Connect a Buy Me a Pie account first")
        return account

    @app.get("/healthz", include_in_schema=False)
    def health():
        return {"status": "ok"}

    @app.get("/account", response_model=AccountStatus)
    def account_status(identity: Identity = Depends(can_read)):
        return AccountStatus(linked=load_account(identity) is not None)

    @app.put("/account", response_model=AccountStatus)
    def link_account(
        payload: AccountInput, identity: Identity = Depends(can_write)
    ):
        account = Credentials(payload.username, payload.pin.get_secret_value())
        upstream.lists(account, verify_login=True)
        store.save(identity, account)
        return AccountStatus(linked=True)

    @app.delete("/account", status_code=204)
    def unlink_account(identity: Identity = Depends(can_write)):
        store.remove(identity)
        return Response(status_code=204)

    @app.get("/lists", response_model=list[ShoppingList])
    def get_lists(identity: Identity = Depends(can_read)):
        return upstream.lists(linked_account(identity))

    @app.post("/lists", response_model=ShoppingList, status_code=201)
    def create_list(payload: NewList, identity: Identity = Depends(can_write)):
        return upstream.create_list(linked_account(identity), payload.name)

    @app.delete("/lists/{list_id}", status_code=204)
    def delete_list(
        list_id: ResourceId, identity: Identity = Depends(can_write)
    ):
        upstream.delete_list(linked_account(identity), list_id)
        return Response(status_code=204)

    @app.get("/lists/{list_id}/items", response_model=list[Item])
    def get_items(list_id: ResourceId, identity: Identity = Depends(can_read)):
        return upstream.items(linked_account(identity), list_id)

    @app.post("/lists/{list_id}/items", response_model=Item, status_code=201)
    def add_item(
        list_id: ResourceId,
        payload: NewItem,
        identity: Identity = Depends(can_write),
    ):
        return upstream.add_item(
            linked_account(identity), list_id, payload.name, payload.amount
        )

    @app.put("/lists/{list_id}/items/{item_id}", status_code=204)
    def replace_item(
        list_id: ResourceId,
        item_id: ResourceId,
        payload: ReplacementItem,
        identity: Identity = Depends(can_write),
    ):
        upstream.replace_item(
            linked_account(identity),
            list_id,
            item_id,
            payload.name,
            payload.amount,
            payload.purchased,
        )
        return Response(status_code=204)

    @app.delete("/lists/{list_id}/items/{item_id}", status_code=204)
    def delete_item(
        list_id: ResourceId,
        item_id: ResourceId,
        identity: Identity = Depends(can_write),
    ):
        upstream.delete_item(linked_account(identity), list_id, item_id)
        return Response(status_code=204)

    return app
