from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx2
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from .storage import Credentials

BASE_URL = "https://app.buymeapie.com"
ID_PATTERN = r"^[A-Za-z0-9_-]{1,128}$"


class ShoppingList(BaseModel):
    id: int | str
    name: str
    items_purchased: int = 0
    items_not_purchased: int = 0


class Item(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int | str
    name: str = Field(validation_alias="title")
    amount: str = ""
    purchased: bool = Field(False, validation_alias="is_purchased")


class UpstreamError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail


class BuyMeAPie:
    def __init__(self, transport: httpx2.AsyncBaseTransport | None = None):
        self.transport = transport

    @asynccontextmanager
    async def session(
        self, credentials: Credentials, *, verify_login: bool = True
    ) -> AsyncIterator[httpx2.AsyncClient]:
        async with httpx2.AsyncClient(
            base_url=BASE_URL,
            auth=(credentials.username, credentials.pin),
            headers={"Accept": "application/json", "Origin": BASE_URL},
            timeout=10,
            transport=self.transport,
        ) as client:
            if verify_login:
                await self.request(client, "GET", "/bauth")
            yield client

    @staticmethod
    async def request(
        client: httpx2.AsyncClient, method: str, path: str, **kwargs
    ):
        try:
            response = await client.request(method, path, **kwargs)
            response.raise_for_status()
        except httpx2.TimeoutException:
            raise UpstreamError(504, "Buy Me a Pie timed out") from None
        except httpx2.HTTPStatusError as exc:
            status = exc.response.status_code
            if status in {401, 403} and path in {"/bauth", "/lists"}:
                raise UpstreamError(
                    422, "Buy Me a Pie rejected the account credentials"
                ) from None
            if status in {403, 404}:
                raise UpstreamError(
                    404, "Buy Me a Pie resource not found"
                ) from None
            raise UpstreamError(502, "Buy Me a Pie request failed") from None
        except httpx2.HTTPError:
            raise UpstreamError(502, "Buy Me a Pie is unavailable") from None
        return response

    @staticmethod
    def parse(response: httpx2.Response, schema):
        try:
            return TypeAdapter(schema).validate_json(response.content)
        except ValidationError:
            raise UpstreamError(
                502, "Unexpected Buy Me a Pie response"
            ) from None

    async def lists(
        self, credentials: Credentials, *, verify_login: bool = False
    ) -> list[ShoppingList]:
        async with self.session(
            credentials, verify_login=verify_login
        ) as client:
            response = await self.request(client, "GET", "/lists")
            return self.parse(response, list[ShoppingList])

    async def create_list(
        self, credentials: Credentials, name: str
    ) -> ShoppingList:
        async with self.session(credentials) as client:
            response = await self.request(
                client,
                "POST",
                "/lists",
                json={
                    "name": name,
                    "items_purchased": 0,
                    "items_not_purchased": 0,
                },
            )
            return self.parse(response, ShoppingList)

    async def delete_list(
        self, credentials: Credentials, list_id: str
    ) -> None:
        async with self.session(credentials) as client:
            await self.request(client, "DELETE", f"/lists/{list_id}")

    async def items(
        self, credentials: Credentials, list_id: str
    ) -> list[Item]:
        async with self.session(credentials) as client:
            response = await self.request(
                client, "GET", f"/lists/{list_id}/items"
            )
            try:
                items = TypeAdapter(list[dict]).validate_json(response.content)
                return [
                    Item.model_validate(item)
                    for item in items
                    if not item.get("deleted")
                ]
            except ValidationError:
                raise UpstreamError(
                    502, "Unexpected Buy Me a Pie response"
                ) from None

    async def add_item(
        self, credentials: Credentials, list_id: str, name: str, amount: str
    ) -> Item:
        async with self.session(credentials) as client:
            response = await self.request(
                client,
                "POST",
                f"/lists/{list_id}/items",
                json={"title": name, "amount": amount, "is_purchased": False},
            )
            return self.parse(response, Item)

    async def replace_item(
        self,
        credentials: Credentials,
        list_id: str,
        item_id: str,
        name: str,
        amount: str,
        purchased: bool,
    ) -> None:
        async with self.session(credentials) as client:
            await self.request(
                client,
                "PUT",
                f"/lists/{list_id}/items/{item_id}",
                json={
                    "title": name,
                    "amount": amount,
                    "is_purchased": purchased,
                },
            )

    async def delete_item(
        self, credentials: Credentials, list_id: str, item_id: str
    ) -> None:
        async with self.session(credentials) as client:
            await self.request(
                client, "DELETE", f"/lists/{list_id}/items/{item_id}"
            )
