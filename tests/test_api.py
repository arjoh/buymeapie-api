import asyncio
import base64
import json
from time import time
from types import SimpleNamespace

import httpx2
import jwt
import pytest
from buymeapy.aio import Client as BuyMeAPieClient
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from buymeapie_api.app import create_app
from buymeapie_api.auth import TokenValidator
from buymeapie_api.storage import AccountStore

ISSUER = "https://id.example.test"
AUDIENCE = "https://groceries.example.test"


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
def api(tmp_path, oauth):
    validator, headers = oauth
    store = AccountStore(tmp_path / "accounts.sqlite3", Fernet.generate_key())
    calls = []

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
                return httpx2.Response(201, json={"id": "new-list", **body})
            return httpx2.Response(200, json=[{"id": 1, "name": username}])
        if path == "/lists/2" or path.startswith("/lists/2/"):
            return httpx2.Response(403)
        if request.method == "GET":
            return httpx2.Response(
                200, json=[{"id": 42, "title": "Bananas"}, {"deleted": True}]
            )
        if request.method == "POST":
            return httpx2.Response(
                201, json={"id": 42, **json.loads(request.content)}
            )
        return httpx2.Response(204)

    with TestClient(
        create_app(
            validator, store, BuyMeAPieClient(httpx2.MockTransport(buymeapie))
        )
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
