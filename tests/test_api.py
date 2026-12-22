import asyncio
import base64
import json
from time import time
from types import SimpleNamespace
from urllib.parse import quote

import httpx2
import jwt
import pytest
from buymeapy import GROUP_COLORS, GROUP_ORDER, ID_PATTERN
from buymeapy.aio import Client as BuyMeAPieClient
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from buymeapie_api.app import create_app
from buymeapie_api.auth import TokenValidator
from buymeapie_api.storage import AccountStore

ISSUER = "https://id.example.test"
AUDIENCE = "https://groceries.example.test"
RESERVED_PRODUCT = " Tea /?#+% & "


@pytest.fixture
def oauth(mocker):
    signing_key = rsa.generate_private_key(
        public_exponent=65537, key_size=2048
    )
    validator = TokenValidator(ISSUER, AUDIENCE, f"{ISSUER}/jwks")
    mocker.patch.object(
        validator.keys,
        "get_signing_key_from_jwt",
        return_value=SimpleNamespace(key=signing_key.public_key()),
    )

    def headers(subject="alice", token_type="at+jwt", **overrides):
        claims = {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": subject,
            "exp": int(time()) + 60,
            "scope": "openid lists:read lists:write",
            **overrides,
        }
        token = jwt.encode(
            claims,
            signing_key,
            algorithm="RS256",
            headers={"typ": token_type, "kid": "test-key"},
        )
        return {"Authorization": f"Bearer {token}"}

    return validator, headers


@pytest.fixture
def api(tmp_path, oauth, request):
    validator, headers = oauth
    store = AccountStore(tmp_path / "accounts.sqlite3", Fernet.generate_key())
    calls = []
    catalogs = {}
    created_lists = {}
    created_items = {}
    root_path, list_id, item_id = getattr(
        request, "param", ("", "new-list", "Item_007")
    )

    async def buymeapie(request):
        scheme, auth = request.headers["authorization"].split()
        assert scheme == "Basic"
        username, pin = base64.b64decode(auth).decode().split(":", 1)
        path = request.url.path
        calls.append((username, request.method, path))
        if path == "/bauth":
            assert request.url.host == "app.buymeapie.com"
            if username == "timeout":
                raise httpx2.ReadTimeout("upstream timed out", request=request)
            if username == "unavailable":
                raise httpx2.ConnectError("connection failed", request=request)
            if username == "server-error":
                return httpx2.Response(500)
            if username == "unexpected-response":
                return httpx2.Response(204)
            if username == "forbidden":
                return httpx2.Response(403)
            return httpx2.Response(200 if pin == "0159" else 401)
        assert request.url.host == "api.buymeapie.com"
        if path == "/lists":
            if pin != "0159":
                return httpx2.Response(401)
            if request.method == "POST":
                body = json.loads(request.content)
                assert body == {
                    "name": "Groceries",
                    "items_purchased": 0,
                    "items_not_purchased": 0,
                }
                created_lists[username] = {"id": list_id, **body}
                return httpx2.Response(201, json=created_lists[username])
            if username == "list-error":
                return httpx2.Response(500)
            lists = [{"id": 1, "name": username}]
            if username in created_lists:
                lists.append(created_lists[username])
            return httpx2.Response(200, json=lists)
        if path == "/unique_items":
            entries = catalogs.setdefault(
                username,
                {
                    username: {"title": username, "group_id": 7},
                    "Coffee": {"title": "Coffee", "group_id": 6},
                },
            )
            return httpx2.Response(200, json=list(entries.values()))
        if path.startswith("/unique_items/"):
            name = path.removeprefix("/unique_items/")
            assert (
                request.url.raw_path
                == ("/unique_items/" + quote(name, safe="")).encode()
            )
            if name == "timeout":
                raise httpx2.ReadTimeout("upstream timed out", request=request)
            if name == "unavailable":
                return httpx2.Response(500)
            entries = catalogs.setdefault(username, {})
            if request.method == "DELETE":
                if entries.pop(name, None) is None:
                    return httpx2.Response(404)
                return httpx2.Response(204)
            body = json.loads(request.content)
            assert set(body) == {"group_id", "use_count", "permanent"}
            entries[name] = {
                "title": name,
                **body,
                "last_use": 10.25,
                "updated_at": 25.5,
            }
            return httpx2.Response(200, json=entries[name])
        if path == "/lists/2" or path.startswith("/lists/2/"):
            return httpx2.Response(403)
        if path == f"/lists/{list_id}/items":
            if username not in created_lists:
                return httpx2.Response(403)
            if request.method == "POST":
                created_items[username] = {
                    "id": item_id,
                    **json.loads(request.content),
                }
                return httpx2.Response(201, json=created_items[username])
            if username in created_items:
                return httpx2.Response(200, json=[created_items[username]])
            return httpx2.Response(200, json=[])
        if path == "/lists/item-error/items":
            raise httpx2.ReadTimeout("upstream timed out", request=request)
        if path == "/lists/grouped/items":
            return httpx2.Response(
                200,
                json=[
                    {"id": 1, "title": "Coffee", "group_id": 0},
                    {"id": 2, "title": "coffee", "group_id": 7},
                    {"id": 3, "title": "unknown"},
                    {
                        "id": 4,
                        "title": "Older",
                        "is_purchased": True,
                        "updated_at": 10,
                    },
                    {
                        "id": 5,
                        "title": "Newer",
                        "is_purchased": True,
                        "updated_at": 20.25,
                    },
                ],
            )
        if path == "/lists/with-response/items/42" and request.method == "PUT":
            body = json.loads(request.content)
            assert "group_id" not in body or body["group_id"] == 0
            return httpx2.Response(
                200, json={"id": 42, "updated_at": 30.75, **body}
            )
        if request.method == "GET":
            return httpx2.Response(
                200, json=[{"id": 42, "title": "Bananas"}, {"deleted": True}]
            )
        if request.method == "POST":
            body = json.loads(request.content)
            assert "group_id" not in body or body["group_id"] == 0
            return httpx2.Response(201, json={"id": 42, **body})
        return httpx2.Response(204)

    with TestClient(
        create_app(
            validator, store, BuyMeAPieClient(httpx2.MockTransport(buymeapie))
        ),
        root_path=root_path,
    ) as client:
        yield client, headers, calls, store.path


def link(client, headers, username, pin="0159"):
    return client.put(
        "/account", headers=headers, json={"username": username, "pin": pin}
    )


def test_accounts_are_isolated(api):
    client, headers, calls, database = api
    alice, bob = headers(), headers("bob")
    assert client.get("/lists", headers=alice).status_code == 409
    assert link(client, alice, "alice@example.test").json() == {"linked": True}
    assert link(client, bob, "bob@example.test").status_code == 200
    assert (
        client.get("/lists", headers=alice).json()[0]["name"]
        == "alice@example.test"
    )
    assert (
        client.get("/lists", headers=bob).json()[0]["name"]
        == "bob@example.test"
    )
    assert client.get("/lists/2/items", headers=alice).status_code == 404
    assert calls[-1] == ("alice@example.test", "GET", "/lists/2/items")
    assert b"alice@example.test" not in database.read_bytes()
    assert b"0159" not in database.read_bytes()


def test_get_lists_uses_one_upstream_request(api):
    client, headers, calls, _ = api
    auth = headers()

    assert link(client, auth, "alice").status_code == 200
    assert calls == [("alice", "GET", "/bauth")]
    calls.clear()

    assert client.get("/lists", headers=auth).status_code == 200
    assert calls == [("alice", "GET", "/lists")]


def test_link_replacement_and_removal(api):
    client, headers, calls, _ = api
    auth = headers()
    assert link(client, auth, "old-account").status_code == 200
    rejected = link(client, auth, "new-account", "my-secret")
    assert rejected.status_code == 422
    assert "my-secret" not in rejected.text
    assert (
        client.get("/lists", headers=auth).json()[0]["name"] == "old-account"
    )
    calls.clear()
    assert link(client, auth, "new-account").status_code == 200
    assert calls == [("new-account", "GET", "/bauth")]
    assert (
        client.get("/lists", headers=auth).json()[0]["name"] == "new-account"
    )
    assert client.delete("/account", headers=auth).status_code == 204
    assert client.get("/account", headers=auth).json() == {"linked": False}


@pytest.mark.parametrize(
    ("username", "pin", "status", "detail"),
    [
        (
            "bad-pin",
            "bad-pin",
            422,
            "Buy Me a Pie rejected the account credentials",
        ),
        (
            "forbidden",
            "0159",
            422,
            "Buy Me a Pie rejected the account credentials",
        ),
        ("timeout", "0159", 504, "Buy Me a Pie timed out"),
        ("unavailable", "0159", 502, "Buy Me a Pie is unavailable"),
        ("server-error", "0159", 502, "Buy Me a Pie request failed"),
        (
            "unexpected-response",
            "0159",
            502,
            "Unexpected Buy Me a Pie response",
        ),
    ],
)
def test_failed_validation_does_not_save_credentials(
    api, username, pin, status, detail
):
    client, headers, calls, _ = api
    auth = headers()

    failed = link(client, auth, username, pin)
    assert failed.status_code == status
    assert failed.json() == {"detail": detail}
    assert client.get("/account", headers=auth).json() == {"linked": False}

    assert link(client, auth, "old-account").status_code == 200
    calls.clear()
    failed = link(client, auth, username, pin)
    assert failed.status_code == status
    assert failed.json() == {"detail": detail}
    assert calls == [(username, "GET", "/bauth")]
    assert (
        client.get("/lists", headers=auth).json()[0]["name"] == "old-account"
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"aud": "https://other.example.test"},
        {"iss": "https://other.example.test"},
        {"exp": 1},
        {"sub": ""},
        {"token_type": "JWT"},
    ],
)
def test_rejects_wrong_tokens(api, overrides):
    client, headers, calls, _ = api
    assert (
        client.get("/lists", headers=headers(**overrides)).status_code == 401
    )
    assert calls == []


def test_permissions_and_missing_token(api):
    client, headers, calls, _ = api
    assert client.get("/lists").status_code == 401
    scopes = headers(scope="openid lists:read")
    assert client.get("/account", headers=scopes).status_code == 200
    assert link(client, scopes, "alice").status_code == 403
    assert (
        client.get(
            "/account", headers=headers(scope="lists:write")
        ).status_code
        == 403
    )
    assert calls == []


def test_list_mutations(api):
    client, headers, calls, _ = api
    auth = headers(scope="lists:write")
    read_only = headers(scope="lists:read")
    payload = {"name": " Groceries "}
    path = "/lists/new-list"

    assert client.post("/lists", headers=auth, json=payload).status_code == 409
    assert client.delete(path, headers=auth).status_code == 409
    assert link(client, auth, "alice").status_code == 200
    calls.clear()
    assert (
        client.post("/lists", headers=read_only, json=payload).status_code
        == 403
    )
    assert client.delete(path, headers=read_only).status_code == 403
    assert client.delete("/lists/invalid!", headers=auth).status_code == 422
    assert calls == []

    created = client.post("/lists", headers=auth, json=payload)
    assert created.status_code == 201
    assert created.json() == {
        "id": "new-list",
        "name": "Groceries",
        "items_purchased": 0,
        "items_not_purchased": 0,
    }
    assert calls[-1] == ("alice", "POST", "/lists")
    assert client.delete(path, headers=auth).status_code == 204
    assert calls[-1] == ("alice", "DELETE", path)
    assert client.delete("/lists/2", headers=auth).status_code == 404


def test_item_operations(api):
    client, headers, calls, _ = api
    auth = headers()
    assert link(client, auth, "alice").status_code == 200
    calls.clear()
    assert client.get("/lists/1/items", headers=auth).json() == [
        {"id": 42, "name": "Bananas", "amount": "", "purchased": False}
    ]
    created = client.post(
        "/lists/1/items",
        headers=auth,
        json={"name": " Tofu ", "amount": "500 g"},
    )
    assert created.status_code == 201
    assert created.json() == {
        "id": 42,
        "name": "Tofu",
        "amount": "500 g",
        "purchased": False,
    }
    path = "/lists/1/items/42"
    assert (
        client.put(
            path, headers=auth, json={**created.json(), "purchased": True}
        ).status_code
        == 204
    )
    assert client.delete(path, headers=auth).status_code == 204
    assert calls == [
        ("alice", "GET", "/lists/1/items"),
        ("alice", "POST", "/lists/1/items"),
        ("alice", "PUT", path),
        ("alice", "DELETE", path),
    ]


def test_validation_does_not_echo_credentials(api):
    client, headers, calls, _ = api
    response = client.put(
        "/account",
        headers=headers(),
        json={"username": "alice", "pin": ["private-value"]},
    )
    assert response.status_code == 422
    assert "private-value" not in response.text
    assert calls == []


def test_upstream_requests_overlap_with_isolated_credentials(tmp_path, oauth):
    validator, headers = oauth
    store = AccountStore(tmp_path / "accounts.sqlite3", Fernet.generate_key())
    pins = {"alice": "0159", "bob": "0268"}
    calls = {username: [] for username in pins}

    async def check_concurrent_requests():
        # Both concurrent requests must reach upstream before either can finish.
        gates = {path: asyncio.Barrier(2) for path in ("/bauth", "/lists")}

        async def buymeapie(request):
            scheme, encoded = request.headers["authorization"].split()
            username, pin = base64.b64decode(encoded).decode().split(":", 1)
            assert scheme == "Basic"
            assert pin == pins[username]
            path = request.url.path
            calls[username].append((request.method, path))
            await gates[path].wait()
            if path == "/bauth":
                return httpx2.Response(200)
            return httpx2.Response(200, json=[{"id": 1, "name": username}])

        upstream = BuyMeAPieClient(httpx2.MockTransport(buymeapie))
        app = create_app(validator, store, upstream)
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url=AUDIENCE
            ) as client,
            asyncio.timeout(5),
        ):
            auth = {username: headers(username) for username in pins}
            linked = await asyncio.gather(
                *(
                    client.put(
                        "/account",
                        headers=auth[username],
                        json={"username": username, "pin": pin},
                    )
                    for username, pin in pins.items()
                )
            )
            assert [response.status_code for response in linked] == [200, 200]

            lists = await asyncio.gather(
                *(
                    client.get("/lists", headers=token)
                    for token in auth.values()
                )
            )
            assert [response.status_code for response in lists] == [200, 200]
            assert [response.json()[0]["name"] for response in lists] == list(
                pins
            )

    asyncio.run(check_concurrent_requests())
    assert calls == {
        username: [("GET", "/bauth"), ("GET", "/lists")] for username in pins
    }


def test_catalog_rest_api_uses_exact_names_and_keeps_accounts_separate(api):
    client, headers, calls, _ = api
    alice, bob = headers(), headers("bob")
    path = "/catalog/" + quote(RESERVED_PRODUCT, safe="")
    write = {"group_id": 7, "use_count": 12, "permanent": True}
    assert client.get("/catalog", headers=alice).status_code == 409
    assert link(client, alice, "alice").status_code == 200
    assert link(client, bob, "bob").status_code == 200
    assert client.get("/catalog", headers=alice).json()[0]["name"] == "alice"
    assert client.get("/catalog", headers=bob).json()[0]["name"] == "bob"

    result = client.put(path, headers=alice, json=write)
    assert result.status_code == 200
    assert result.json() == {
        "name": RESERVED_PRODUCT,
        **write,
        "last_use": 10.25,
        "updated_at": 25.5,
    }
    assert calls[-1] == ("alice", "PUT", f"/unique_items/{RESERVED_PRODUCT}")
    result = client.get("/catalog", headers=alice, params={"q": "tEA /?"})
    assert [entry["name"] for entry in result.json()] == [RESERVED_PRODUCT]
    assert client.get(path, headers=alice).status_code == 200
    assert client.get(path, headers=bob).status_code == 404
    for other_name in (RESERVED_PRODUCT.lower(), RESERVED_PRODUCT.strip()):
        result = client.get(
            "/catalog/" + quote(other_name, safe=""), headers=alice
        )
        assert result.status_code == 404

    updated = client.patch(
        path,
        headers=alice,
        json={"group_id": 0},
    )
    assert updated.status_code == 200
    assert updated.json() == {
        "name": RESERVED_PRODUCT,
        **write,
        "group_id": 0,
        "last_use": 10.25,
        "updated_at": 25.5,
    }
    assert client.delete(path, headers=bob).status_code == 404
    assert client.delete(path, headers=alice).status_code == 204
    assert client.get(path, headers=alice).status_code == 404


@pytest.mark.parametrize(
    "name",
    [
        "Bananen",
        "Crème brûlée 🍌",
        "Tea / Ginger? + 10% #1 &",
        "A%2FB%25C%23D",
        "a/../b",
        "a//b",
        "/leading/trailing/",
        "item/group",
        " item ",
    ],
)
def test_catalog_product_path_encodes_exact_name_once(api, name):
    test_client, headers, calls, _ = api
    auth = headers()
    assert link(test_client, auth, "alice").status_code == 200

    # ASGITransport models the single URL-decoding pass used by Uvicorn.
    # Starlette's synchronous TestClient decodes percent escapes twice.
    async def run():
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=test_client.app),
            base_url="http://test",
            headers=auth,
        ) as client:
            path = "/catalog/" + quote(name, safe="")
            payload = {"group_id": 7, "use_count": 12, "permanent": True}
            created = await client.put(path, json=payload)
            assert created.status_code == 200
            assert created.json()["name"] == name
            assert calls[-1] == ("alice", "PUT", f"/unique_items/{name}")
            product = await client.get(path)
            assert product.status_code == 200
            assert product.json()["name"] == name
            updated = await client.patch(path, json={"group_id": 0})
            assert updated.status_code == 200
            assert updated.json()["name"] == name
            assert updated.json()["group_id"] == 0
            assert calls[-1] == ("alice", "PUT", f"/unique_items/{name}")
            assert (await client.delete(path)).status_code == 204
            assert calls[-1] == ("alice", "DELETE", f"/unique_items/{name}")
            assert (await client.get(path)).status_code == 404

    asyncio.run(run())


def test_openapi_catalog_item_uses_path_parameter(api):
    client, _, _, _ = api
    paths = client.get("/openapi.json").json()["paths"]
    assert set(paths["/catalog/{name}"]) == {"get", "put", "patch", "delete"}
    assert "/catalog/item" not in paths
    for operation in paths["/catalog/{name}"].values():
        param = next(p for p in operation["parameters"] if p["name"] == "name")
        assert param["in"] == "path"
        assert param["required"] is True


def test_catalog_permissions_validation_and_upstream_errors(api):
    client, headers, calls, _ = api
    auth = headers()
    read, write = headers(scope="lists:read"), headers(scope="lists:write")
    assert link(client, auth, "alice").status_code == 200
    calls.clear()
    for path in (
        "/catalog",
        "/catalog/Coffee",
        "/groups",
        "/lists/1/items?view=grouped",
    ):
        assert client.get(path).status_code == 401
        assert client.get(path, headers=write).status_code == 403
    assert (
        client.put(
            "/catalog/Coffee",
            headers=read,
            json={"group_id": 3, "permanent": False, "use_count": 0},
        ).status_code
        == 403
    )
    assert (
        client.patch(
            "/catalog/Coffee",
            headers=read,
            json={"group_id": 3},
        ).status_code
        == 403
    )
    assert client.delete("/catalog/Coffee", headers=read).status_code == 403
    for name in ("", " ", "%2E", "%2E%2E"):
        # Encoded dots exercise validation rather than client normalization.
        result = client.delete(f"/catalog/{name}", headers=write)
        assert result.status_code == 422
    for group_id in (-1, 29, None, "1", True):
        for method, path, body in (
            (
                client.put,
                "/catalog/Coffee",
                {"permanent": False, "use_count": 0},
            ),
            (client.patch, "/catalog/Coffee", {}),
        ):
            result = method(
                path,
                headers=write,
                json={**body, "group_id": group_id},
            )
            assert result.status_code == 422
    assert calls == []
    for name, status in (("timeout", 504), ("unavailable", 502)):
        assert (
            client.delete(f"/catalog/{name}", headers=write).status_code
            == status
        )


def test_group_metadata_and_opt_in_item_sorting(api):
    client, headers, calls, _ = api
    auth = headers()
    assert link(client, auth, "alice").status_code == 200
    calls.clear()
    groups = client.get("/groups", headers=auth).json()
    assert groups == [
        {"id": group, "color": GROUP_COLORS.get(group)}
        for group in GROUP_ORDER
    ]
    assert calls == []

    path = "/lists/grouped/items"
    plain = client.get(path, headers=auth).json()
    assert [item["id"] for item in plain] == [1, 2, 3, 4, 5]
    assert plain[0]["group_id"] == 0
    assert plain[-1]["updated_at"] == 20.25
    assert "effective_group_id" not in plain[0]
    assert calls == [("alice", "GET", path)]
    assert (
        client.get(path, headers=auth, params={"view": "plain"}).json()
        == plain
    )
    assert calls == [("alice", "GET", path)] * 2
    invalid = client.get(path, headers=auth, params={"view": "unknown"})
    assert invalid.status_code == 422
    assert len(calls) == 2
    grouped = client.get(path, headers=auth, params={"view": "grouped"}).json()
    assert [item["id"] for item in grouped] == [2, 1, 3, 5, 4]
    assert [item["effective_group_id"] for item in grouped] == [7, 6, 0, 0, 0]
    assert grouped[1]["group_id"] == 0
    assert "group_id" not in grouped[2]
    assert calls[2:] == [
        ("alice", "GET", path),
        ("alice", "GET", "/unique_items"),
    ]


def test_openapi_grouped_view_is_optional_query_parameter(api):
    client, _, _, _ = api
    paths = client.get("/openapi.json").json()["paths"]
    assert "/lists/{list_id}/items/grouped" not in paths
    operation = paths["/lists/{list_id}/items"]["get"]
    view = next(p for p in operation["parameters"] if p["name"] == "view")
    assert view["in"] == "query" and view["required"] is False
    assert view["schema"]["enum"] == ["plain", "grouped"]
    assert view["schema"]["default"] == "plain"
    schema = operation["responses"]["200"]["content"]["application/json"][
        "schema"
    ]
    refs = {branch["items"]["$ref"] for branch in schema["anyOf"]}
    assert refs == {
        "#/components/schemas/Item",
        "#/components/schemas/GroupedItem",
    }


@pytest.mark.parametrize("method", ["POST", "PUT"])
def test_item_group_omission_zero_and_non_nullable_validation(api, method):
    client, headers, calls, _ = api
    auth = headers()
    assert link(client, auth, "alice").status_code == 200
    calls.clear()
    path = "/lists/with-response/items"
    if method == "PUT":
        path += "/42"
    payload = {"name": "Tea /?#+%", "amount": "500 g", "purchased": False}

    for invalid in (None, -1, 29, True, "0"):
        result = client.request(
            method, path, headers=auth, json={**payload, "group_id": invalid}
        )
        assert result.status_code == 422
    assert calls == []

    omitted = client.request(method, path, headers=auth, json=payload)
    explicit = client.request(
        method, path, headers=auth, json={**payload, "group_id": 0}
    )
    assert (
        omitted.status_code
        == explicit.status_code
        == (200 if method == "PUT" else 201)
    )
    assert omitted.json()["name"] == payload["name"]
    assert "group_id" not in omitted.json()
    assert explicit.json()["group_id"] == 0
    if method == "PUT":
        assert explicit.json()["updated_at"] == 30.75
    assert calls == [("alice", method, path)] * 2


def test_openapi_item_group_is_omittable_and_non_nullable(api):
    client, _, _, _ = api
    document = client.get("/openapi.json").json()
    schemas = document["components"]["schemas"]
    for name in ("NewItem", "ReplacementItem"):
        schema = schemas[name]
        assert "group_id" not in schema["required"]
        prop = schema["properties"]["group_id"]
        assert prop["type"] == "integer"
        assert prop["minimum"] == 0 and prop["maximum"] == 28
        assert "default" not in prop
    replacement = document["paths"]["/lists/{list_id}/items/{item_id}"]["put"]
    assert {"200", "204", "422"} <= set(replacement["responses"])


def test_resource_reads_use_exact_ids_and_one_collection_call(api):
    client, headers, calls, _ = api
    auth = headers()
    assert link(client, auth, "alice").status_code == 200
    calls.clear()

    result = client.get("/lists/1", headers=auth)
    assert result.status_code == 200
    assert result.json()["id"] == 1
    assert result.json()["name"] == "alice"
    assert client.get("/lists/01", headers=auth).status_code == 404

    item_path = "/lists/1/items"
    result = client.get(f"{item_path}/42", headers=auth)
    assert result.status_code == 200
    assert result.json() == {
        "id": 42,
        "name": "Bananas",
        "amount": "",
        "purchased": False,
    }
    assert client.get(f"{item_path}/042", headers=auth).status_code == 404
    assert client.get("/lists/2/items/42", headers=auth).status_code == 404
    assert calls == [
        ("alice", "GET", "/lists"),
        ("alice", "GET", "/lists"),
        ("alice", "GET", item_path),
        ("alice", "GET", item_path),
        ("alice", "GET", "/lists/2/items"),
    ]


def test_resource_reads_keep_auth_validation_and_upstream_errors(api):
    client, headers, calls, _ = api
    auth = headers()
    for path in ("/lists/1", "/lists/1/items/42"):
        assert client.get(path).status_code == 401
        result = client.get(path, headers=headers(scope="lists:write"))
        assert result.status_code == 403
        assert client.get(path, headers=auth).status_code == 409
    assert calls == []
    assert link(client, auth, "list-error").status_code == 200
    calls.clear()
    assert client.get("/lists/bad!", headers=auth).status_code == 422
    assert client.get("/lists/1/items/bad!", headers=auth).status_code == 422
    assert calls == []

    result = client.get("/lists/1", headers=auth)
    assert result.status_code == 502
    assert result.json() == {"detail": "Buy Me a Pie request failed"}
    result = client.get("/lists/item-error/items/42", headers=auth)
    assert result.status_code == 504
    assert result.json() == {"detail": "Buy Me a Pie timed out"}


@pytest.mark.parametrize(
    ("api", "expected_prefix", "list_id", "item_id"),
    [
        ((prefix, list_id, item_id), quote(prefix), list_id, item_id)
        for prefix in ("", "/groceries", "/my groceries")
        for list_id, item_id in (
            ("new-list", "Item_007"),
            ("00Ab.c_-1", "007.It_em-2"),
        )
    ],
    indirect=["api"],
)
def test_created_locations_are_readable_and_account_scoped(
    api, expected_prefix, list_id, item_id
):
    client, headers, calls, _ = api
    alice, bob = headers(), headers("bob")
    assert link(client, alice, "alice").status_code == 200
    assert link(client, bob, "bob").status_code == 200
    calls.clear()

    created = client.post(
        "/lists",
        headers={**alice, "Host": "untrusted.example"},
        json={"name": "Groceries"},
    )
    assert created.status_code == 201
    assert created.json()["id"] == list_id
    list_location = created.headers["Location"]
    assert list_location == f"{expected_prefix}/lists/{list_id}"
    assert client.get(list_location, headers=alice).json() == created.json()
    assert client.get(list_location, headers=bob).status_code == 404
    assert (
        client.get(
            list_location.removesuffix(list_id) + list_id.upper(),
            headers=alice,
        ).status_code
        == 404
    )

    items_path = f"{list_location}/items"
    added = client.post(items_path, headers=alice, json={"name": "Bananas"})
    assert added.status_code == 201
    assert added.json()["id"] == item_id
    item_location = added.headers["Location"]
    assert item_location == f"{items_path}/{item_id}"
    assert client.get(item_location, headers=alice).json() == added.json()
    assert client.get(item_location, headers=bob).status_code == 404
    assert (
        client.get(
            item_location.removesuffix(item_id) + item_id.lower(),
            headers=alice,
        ).status_code
        == 404
    )
    assert ("alice", "POST", f"/lists/{list_id}/items") in calls
    assert ("alice", "GET", f"/lists/{list_id}/items") in calls
    assert all(path != "/unique_items" for _, _, path in calls)


def test_period_ids_preserved_in_item_and_list_mutations(api):
    client, headers, calls, _ = api
    auth = headers()
    assert link(client, auth, "alice").status_code == 200
    calls.clear()
    list_path = "/lists/00Ab.c_-1"
    item_path = f"{list_path}/items/007.It_em-2"
    assert (
        client.put(
            item_path,
            headers=auth,
            json={"name": "Bananas", "purchased": True},
        ).status_code
        == 204
    )
    assert client.delete(item_path, headers=auth).status_code == 204
    assert client.delete(list_path, headers=auth).status_code == 204
    assert calls == [
        ("alice", "PUT", item_path),
        ("alice", "DELETE", item_path),
        ("alice", "DELETE", list_path),
    ]


@pytest.mark.parametrize(
    ("unsafe_id", "status"),
    [
        ("%2E", 422),
        ("%2E%2E", 422),
        ("bad%2Fid", 404),
        ("bad%252Fid", 404),
        ("bad%25252Fid", 422),
        ("bad%255Cid", 422),
        ("bad%3Fid", 422),
        ("bad%23id", 422),
        ("bad%20id", 422),
        ("bad%0Aid", 422),
        ("bad%21id", 422),
        ("x" * 129, 422),
    ],
)
def test_unsafe_resource_ids_never_reach_upstream(api, unsafe_id, status):
    client, headers, calls, _ = api
    auth = headers()
    assert link(client, auth, "alice").status_code == 200
    calls.clear()
    for path in (f"/lists/{unsafe_id}", f"/lists/1/items/{unsafe_id}"):
        assert client.get(path, headers=auth).status_code == status
        assert client.delete(path, headers=auth).status_code == status
    assert (
        client.post(
            f"/lists/{unsafe_id}/items", headers=auth, json={"name": "Bananas"}
        ).status_code
        == status
    )
    assert (
        client.put(
            f"/lists/1/items/{unsafe_id}",
            headers=auth,
            json={"name": "Bananas", "purchased": True},
        ).status_code
        == status
    )
    assert calls == []


@pytest.mark.parametrize(
    ("api", "path"),
    [
        (("", "..", "Item_007"), "/lists"),
        (("", "new-list", "bad/id"), "/lists/new-list/items"),
    ],
    indirect=["api"],
)
def test_unexpected_created_id_returns_502_without_retry(api, path):
    client, headers, calls, _ = api
    auth = headers()
    assert link(client, auth, "alice").status_code == 200
    if path != "/lists":
        assert (
            client.post(
                "/lists", headers=auth, json={"name": "Groceries"}
            ).status_code
            == 201
        )
    calls.clear()
    response = client.post(
        path,
        headers=auth,
        json={"name": "Groceries" if path == "/lists" else "Bananas"},
    )
    assert response.status_code == 502
    assert response.json() == {"detail": "Unexpected Buy Me a Pie response"}
    assert "Location" not in response.headers
    assert calls == [("alice", "POST", path)]


def test_openapi_documents_locations_and_single_resource_reads(api):
    client, _, _, _ = api
    paths = client.get("/openapi.json").json()["paths"]
    for path in ("/lists", "/lists/{list_id}/items"):
        location = paths[path]["post"]["responses"]["201"]["headers"][
            "Location"
        ]
        assert location["schema"]["format"] == "uri-reference"
    for path in ("/lists/{list_id}", "/lists/{list_id}/items/{item_id}"):
        operation = paths[path]["get"]
        assert "404" in operation["responses"]
        assert "lists:read" in operation["description"]
        assert all(
            parameter["schema"]["pattern"] == ID_PATTERN
            for parameter in operation["parameters"]
            if parameter["in"] == "path"
        )
