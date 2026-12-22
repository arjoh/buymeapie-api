import os
from contextlib import asynccontextmanager
from pathlib import Path as FilePath
from typing import Annotated, Literal
from urllib.parse import quote

from buymeapy import (
    GROUP_COLORS,
    GROUP_ORDER,
    ID_PATTERN,
    CatalogItem,
    Credentials,
    Item,
    ShoppingList,
    UpstreamError,
    effective_group_id,
    item_sort_key,
)
from buymeapy.aio import Client as BuyMeAPieClient
from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AfterValidator, BaseModel, Field

from .accounts import AccountInput, AccountLinks, Name
from .auth import Identity, TokenValidator
from .connect import ConnectSettings, add_connect_page
from .storage import AccountStore

READ = "lists:read"
WRITE = "lists:write"
ResourceId = Annotated[
    str,
    Path(
        pattern=ID_PATTERN,
        description="Exact, case-sensitive resource ID, including periods.",
    ),
]
bearer = HTTPBearer(auto_error=False)
CREATED_RESOURCE = {
    201: {
        "headers": {
            "Location": {
                "description": "Path of the created resource, including any API prefix.",
                "schema": {"type": "string", "format": "uri-reference"},
            }
        }
    }
}


def resource_location(request: Request, route: str, **params: str) -> str:
    prefix = request.scope.get("root_path", "").rstrip("/")
    return quote(prefix + request.app.url_path_for(route, **params))


class AccountStatus(BaseModel):
    linked: bool


class NewList(BaseModel):
    name: Name


WritableGroup = Annotated[int, Field(strict=True, ge=0, le=28)]


def validate_catalog_name(name: str) -> str:
    if not name.strip() or name in {".", ".."}:
        raise ValueError("Invalid catalog product name")
    return name


CatalogName = Annotated[
    str,
    Path(
        min_length=1,
        description="Exact, case-sensitive product name, URL-encoded as a path.",
    ),
    AfterValidator(validate_catalog_name),
]


class CatalogGroup(BaseModel):
    group_id: WritableGroup


class CatalogReplacement(CatalogGroup):
    permanent: bool
    use_count: Annotated[int, Field(strict=True, ge=0)]


class Group(BaseModel):
    id: int
    color: str | None


class GroupedItem(Item):
    effective_group_id: int


class NewItem(BaseModel):
    name: Name
    amount: str = Field(default="", max_length=100)
    # A default makes the field omittable; only explicitly set fields are sent.
    group_id: WritableGroup = Field(
        default_factory=int,
        description="Omit to leave the raw group unspecified. Zero clears it.",
    )

    def group_arguments(self) -> dict[str, int]:
        return self.model_dump(include={"group_id"}, exclude_unset=True)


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

    @app.get("/groups", response_model=list[Group])
    async def get_groups(identity: Identity = Depends(can_read)):
        """Return group order and colors with `lists:read`.

        Group zero has no color.
        """
        await linked_account(identity)
        return [
            Group(id=group_id, color=GROUP_COLORS.get(group_id))
            for group_id in GROUP_ORDER
        ]

    @app.get("/catalog", response_model=list[CatalogItem])
    async def get_catalog(
        identity: Identity = Depends(can_read),
        q: Annotated[
            str | None,
            Query(
                description="Case-insensitive substring of the product name."
            ),
        ] = None,
    ):
        """Read or search the linked account's catalog with `lists:read`."""
        entries = await upstream.catalog(await linked_account(identity))
        if q is None:
            return entries
        query = q.casefold()
        return [entry for entry in entries if query in entry.name.casefold()]

    @app.get("/catalog/{name:path}", response_model=CatalogItem)
    async def get_catalog_item(
        name: CatalogName, identity: Identity = Depends(can_read)
    ):
        """Look up a product by exact name with `lists:read`."""
        entries = await upstream.catalog(await linked_account(identity))
        for entry in entries:
            if entry.name == name:
                return entry
        raise HTTPException(404, "Buy Me a Pie catalog product not found")

    @app.put("/catalog/{name:path}", response_model=CatalogItem)
    async def put_catalog_item(
        name: CatalogName,
        payload: CatalogReplacement,
        identity: Identity = Depends(can_write),
    ):
        """Create or replace account-wide product metadata with `lists:write`."""
        account = await linked_account(identity)
        return await upstream.put_catalog_item(
            account, CatalogItem(name=name, **payload.model_dump())
        )

    @app.patch("/catalog/{name:path}", response_model=CatalogItem)
    async def set_catalog_group(
        name: CatalogName,
        payload: CatalogGroup,
        identity: Identity = Depends(can_write),
    ):
        """Change the account-wide group with `lists:write`.

        The client's operation preserves other catalog metadata.
        """
        account = await linked_account(identity)
        return await upstream.set_item_group(account, name, payload.group_id)

    @app.delete("/catalog/{name:path}", status_code=204)
    async def delete_catalog_item(
        name: CatalogName, identity: Identity = Depends(can_write)
    ):
        """Delete a catalog product with `lists:write`.

        Deletion can remove the product from multiple lists in the linked account.
        """
        await upstream.delete_catalog_item(
            await linked_account(identity), name
        )
        return Response(status_code=204)

    @app.get("/lists", response_model=list[ShoppingList])
    async def get_lists(identity: Identity = Depends(can_read)):
        account = await linked_account(identity)
        return await upstream.lists(account)

    @app.get(
        "/lists/{list_id}",
        response_model=ShoppingList,
        responses={404: {"description": "List not found"}},
    )
    async def get_list(
        list_id: ResourceId, identity: Identity = Depends(can_read)
    ):
        """Read one list by exact ID with `lists:read`."""
        account = await linked_account(identity)
        for shopping_list in await upstream.lists(account):
            if str(shopping_list.id) == list_id:
                return shopping_list
        raise HTTPException(404, "Buy Me a Pie list not found")

    @app.post(
        "/lists",
        response_model=ShoppingList,
        status_code=201,
        responses=CREATED_RESOURCE,
    )
    async def create_list(
        payload: NewList,
        request: Request,
        response: Response,
        identity: Identity = Depends(can_write),
    ):
        account = await linked_account(identity)
        shopping_list = await upstream.create_list(account, payload.name)
        response.headers["Location"] = resource_location(
            request, "get_list", list_id=str(shopping_list.id)
        )
        return shopping_list

    @app.delete("/lists/{list_id}", status_code=204)
    async def delete_list(
        list_id: ResourceId, identity: Identity = Depends(can_write)
    ):
        account = await linked_account(identity)
        await upstream.delete_list(account, list_id)
        return Response(status_code=204)

    @app.get(
        "/lists/{list_id}/items",
        response_model=list[GroupedItem] | list[Item],
        response_model_exclude_none=True,
    )
    async def get_items(
        list_id: ResourceId,
        identity: Identity = Depends(can_read),
        view: Annotated[
            Literal["plain", "grouped"],
            Query(
                description="Use grouped for effective groups and webapp order."
            ),
        ] = "plain",
    ):
        """Read items with `lists:read`.

        The plain view returns raw upstream items. In the grouped view,
        `effective_group_id` prefers the exact-name catalog match,
        then the raw `group_id`, then zero.
        """
        account = await linked_account(identity)
        items = await upstream.items(account, list_id)
        if view == "plain":
            return items
        catalog = {
            entry.name: entry for entry in await upstream.catalog(account)
        }
        return [
            GroupedItem(
                **item.model_dump(),
                effective_group_id=effective_group_id(item, catalog),
            )
            for item in sorted(
                items, key=lambda item: item_sort_key(item, catalog)
            )
        ]

    @app.get(
        "/lists/{list_id}/items/{item_id}",
        response_model=Item,
        response_model_exclude_none=True,
        responses={404: {"description": "Item or list not found"}},
    )
    async def get_item(
        list_id: ResourceId,
        item_id: ResourceId,
        identity: Identity = Depends(can_read),
    ):
        """Read one list item by exact ID with `lists:read`."""
        account = await linked_account(identity)
        for item in await upstream.items(account, list_id):
            if str(item.id) == item_id:
                return item
        raise HTTPException(404, "Buy Me a Pie list item not found")

    @app.post(
        "/lists/{list_id}/items",
        response_model=Item,
        response_model_exclude_none=True,
        status_code=201,
        responses=CREATED_RESOURCE,
    )
    async def add_item(
        list_id: ResourceId,
        payload: NewItem,
        request: Request,
        response: Response,
        identity: Identity = Depends(can_write),
    ):
        account = await linked_account(identity)
        item = await upstream.add_item(
            account,
            list_id,
            payload.name,
            payload.amount,
            **payload.group_arguments(),
        )
        response.headers["Location"] = resource_location(
            request, "get_item", list_id=list_id, item_id=str(item.id)
        )
        return item

    @app.put(
        "/lists/{list_id}/items/{item_id}",
        response_model=Item,
        response_model_exclude_none=True,
        responses={204: {"description": "Upstream supplied no updated item"}},
    )
    async def replace_item(
        list_id: ResourceId,
        item_id: ResourceId,
        payload: ReplacementItem,
        identity: Identity = Depends(can_write),
    ):
        account = await linked_account(identity)
        item = await upstream.replace_item(
            account,
            list_id,
            item_id,
            payload.name,
            payload.amount,
            payload.purchased,
            **payload.group_arguments(),
        )
        return item if item is not None else Response(status_code=204)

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
