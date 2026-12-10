import re
from base64 import b64decode, urlsafe_b64encode
from hashlib import sha256
from json import loads
from time import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx2
import jwt
import pytest
from authlib.integrations.starlette_client import OAuth
from buymeapy import Credentials
from buymeapy.aio import Client as BuyMeAPieClient
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from buymeapie_api.app import create_app
from buymeapie_api.auth import Identity, TokenValidator
from buymeapie_api.connect import ConnectSettings
from buymeapie_api.storage import AccountStore

ISSUER = "https://id.example.test"
ORIGIN = "https://groceries.example.test"


@pytest.fixture
def root_path():
    return ""


@pytest.fixture
def browser_setup(tmp_path, monkeypatch, request, root_path):
    callback = f"{ORIGIN}{root_path}/connect/callback"
    test_token_scope = getattr(request, "param", "")
    for key, value in {
        "OIDC_ISSUER": ISSUER,
        "OIDC_AUDIENCE": ORIGIN,
        "CONNECT_OIDC_CLIENT_ID": "browser",
        "CONNECT_OIDC_CLIENT_SECRET": "client-secret",
        "CONNECT_REDIRECT_URI": callback,
        "CONNECT_SESSION_SECRET": "a" * 64,
        "CONNECT_SHOW_TEST_TOKEN": "true" if test_token_scope else "false",
    }.items():
        monkeypatch.setenv(key, value)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    metadata = {
        "issuer": ISSUER,
        "authorization_endpoint": f"{ISSUER}/sign-in",
        "token_endpoint": f"{ISSUER}/redeem",
        "jwks_uri": f"{ISSUER}/keys",
        "id_token_signing_alg_values_supported": ["RS256"],
    }
    grants = {}

    def api_token(subject, scope):
        return jwt.encode(
            {
                "iss": ISSUER,
                "aud": ORIGIN,
                "sub": subject,
                "exp": int(time()) + 300,
                "scope": scope,
            },
            key,
            algorithm="RS256",
            headers={"typ": "at+jwt"},
        )

    def provider(request):
        if request.url.path == "/.well-known/openid-configuration":
            return httpx2.Response(200, json=metadata)
        if request.url.path == "/keys":
            return httpx2.Response(
                200, json={"keys": [{**jwk, "kid": "id-key"}]}
            )
        assert request.url.path == "/redeem"
        assert request.headers["authorization"].startswith("Basic ")
        body = parse_qs(request.content.decode())
        assert body["redirect_uri"] == [callback]
        grant, claims = grants.pop(body["code"][0])
        verifier = body["code_verifier"][0]
        challenge = urlsafe_b64encode(sha256(verifier.encode()).digest())
        assert grant["code_challenge"] == challenge.rstrip(b"=").decode()
        token = jwt.encode(
            claims, key, algorithm="RS256", headers={"kid": "id-key"}
        )
        return httpx2.Response(
            200,
            json={
                "access_token": (
                    api_token(claims["sub"], test_token_scope)
                    if "resource" in grant
                    else "unused-provider-access-token"
                ),
                "refresh_token": "private-refresh-token",
                "token_type": "Bearer",
                "id_token": token,
            },
        )

    class MockOAuth(OAuth):
        def register(self, name, **kwargs):
            kwargs["client_kwargs"]["transport"] = httpx2.MockTransport(
                provider
            )
            return super().register(name, **kwargs)

    monkeypatch.setattr("buymeapie_api.connect.OAuth", MockOAuth)

    def begin_login(client):
        response = client.get(f"{root_path}/connect", follow_redirects=False)
        assert response.status_code == 302
        cookie = response.headers["set-cookie"].lower()
        assert all(
            flag in cookie.split("; ")
            for flag in ("httponly", "secure", "samesite=lax", "path=/")
        )
        authorize = urlsplit(response.headers["location"])
        assert (
            f"{authorize.scheme}://{authorize.netloc}{authorize.path}"
            == metadata["authorization_endpoint"]
        )
        grant = {k: v[0] for k, v in parse_qs(authorize.query).items()}
        assert grant["redirect_uri"] == callback
        if test_token_scope:
            assert grant["resource"] == ORIGIN
            assert grant["scope"] == "openid lists:read lists:write"
        else:
            assert "resource" not in grant
            assert grant["scope"] == "openid"
        assert grant["code_challenge_method"] == "S256"
        return grant

    def login(client, subject="alice", **overrides):
        grant = begin_login(client)
        now = int(time())
        grants[subject] = (
            grant,
            {
                "iss": ISSUER,
                "sub": subject,
                "aud": "browser",
                "exp": now + 300,
                "iat": now,
                "nonce": grant["nonce"],
                **overrides,
            },
        )
        return client.get(
            f"{root_path}/connect/callback",
            params={"code": subject, "state": grant["state"]},
            follow_redirects=False,
        )

    def buymeapie(request):
        assert str(request.url) == "https://app.buymeapie.com/bauth"
        assert request.method == "GET"
        scheme, encoded = request.headers["authorization"].split()
        assert scheme == "Basic"
        auth = b64decode(encoded).decode()
        return httpx2.Response(200 if auth.endswith(":0159") else 401)

    store = AccountStore(tmp_path / "accounts.sqlite3", Fernet.generate_key())
    upstream = BuyMeAPieClient(httpx2.MockTransport(buymeapie))
    validator = TokenValidator(ISSUER, ORIGIN, metadata["jwks_uri"])
    monkeypatch.setattr(
        validator.keys,
        "get_signing_key_from_jwt",
        lambda token: SimpleNamespace(key=key.public_key()),
    )
    access_token = api_token("alice", "lists:read")
    with TestClient(
        create_app(validator, store, upstream),
        base_url=ORIGIN,
        root_path=root_path,
    ) as client:
        yield client, store, begin_login, login, {
            "Authorization": f"Bearer {access_token}"
        }


def csrf_from(response):
    assert response.status_code == 200
    return re.search(r'name="csrf" value="([^"]+)"', response.text)[1]


def test_invalid_callback_path_reports_path_error(browser_setup, monkeypatch):
    monkeypatch.setenv(
        "CONNECT_REDIRECT_URI", f"{ORIGIN}/groceries/connect/callback/"
    )

    with pytest.raises(
        ValueError,
        match="CONNECT_REDIRECT_URI path must end in '/connect/callback'",
    ):
        ConnectSettings.from_env()


def test_nonlocal_http_callback_reports_scheme_error(
    browser_setup, monkeypatch
):
    monkeypatch.setenv(
        "CONNECT_REDIRECT_URI",
        "http://groceries.example.test/connect/callback",
    )

    with pytest.raises(
        ValueError, match="CONNECT_REDIRECT_URI must use HTTPS"
    ):
        ConnectSettings.from_env()


@pytest.mark.parametrize("root_path", ["", "/groceries"])
def test_link_lifecycle_and_user_isolation(browser_setup, root_path):
    client, store, _, login, bearer = browser_setup
    home = client.get(f"{root_path}/", follow_redirects=False)
    assert home.status_code == 307
    assert home.headers["location"] == f"{root_path}/connect"
    alice = Identity(ISSUER, "alice")
    bob = Identity(ISSUER, "bob")
    client.portal.call(store.save, bob, Credentials("bob-private", "0159"))
    assert (
        client.post(
            f"{root_path}/connect", data={"username": "alice", "pin": "0159"}
        ).status_code
        == 401
    )
    callback = login(client)
    assert callback.status_code == 303
    assert callback.headers["location"] == f"{root_path}/connect"
    page = client.get(f"{root_path}/connect")
    assert "No account connected" in page.text
    assert f'action="{root_path}/connect"' in page.text
    assert f'action="{root_path}/connect/logout"' in page.text
    assert "API access token" not in page.text
    assert (
        f'href="{root_path}/docs"' in page.text
        and "Open Swagger UI" in page.text
    )
    assert client.post(f"{root_path}/docs").status_code == 405
    assert "bob-private" not in page.text
    csrf = csrf_from(page)

    assert (
        client.post(
            f"{root_path}/connect",
            data={"username": "alice", "pin": "0159", "csrf": "wrong"},
        ).status_code
        == 403
    )
    assert client.portal.call(store.get, alice) is None
    response = client.post(
        f"{root_path}/connect",
        data={"username": " Alice <test> ", "pin": "0159", "csrf": csrf},
    )
    assert response.url.path == f"{root_path}/connect"
    assert f'action="{root_path}/connect/unlink"' in response.text
    assert "Alice &lt;test&gt;" in response.text
    assert "0159" not in response.text
    assert response.headers["cache-control"] == "no-store"
    unauthorized = client.get(f"{root_path}/account")
    assert "buymeapie_connect=" in unauthorized.request.headers["cookie"]
    assert unauthorized.status_code == 401
    assert client.get(f"{root_path}/account", headers=bearer).json() == {
        "linked": True
    }

    rejected = client.post(
        f"{root_path}/connect",
        data={"username": "wrong", "pin": "secret", "csrf": csrf},
    )
    assert rejected.status_code == 422
    assert "secret" not in rejected.text
    assert client.portal.call(store.get, alice).username == "Alice <test>"
    assert (
        client.post(
            f"{root_path}/connect",
            data={"username": "new-alice", "pin": "0159", "csrf": csrf},
        ).status_code
        == 200
    )
    assert client.portal.call(store.get, alice).username == "new-alice"

    assert client.post(f"{root_path}/connect/unlink").status_code == 403
    unlinked = client.post(
        f"{root_path}/connect/unlink",
        data={"csrf": csrf},
        follow_redirects=False,
    )
    assert unlinked.status_code == 303
    assert unlinked.headers["location"] == f"{root_path}/connect"
    assert client.portal.call(store.get, alice) is None
    assert client.portal.call(store.get, bob).username == "bob-private"
    assert client.get(f"{root_path}/account", headers=bearer).json() == {
        "linked": False
    }
    signed_out = client.post(
        f"{root_path}/connect/logout", data={"csrf": csrf}
    )
    assert signed_out.status_code == 200
    assert f'href="{root_path}/connect"' in signed_out.text
    assert (
        client.post(
            f"{root_path}/connect/unlink", data={"csrf": csrf}
        ).status_code
        == 401
    )
    assert login(client, "bob").status_code == 303
    assert "bob-private" in client.get(f"{root_path}/connect").text


def test_callback_rejects_wrong_state(browser_setup):
    client, _, begin_login, _, _ = browser_setup
    begin_login(client)
    response = client.get("/connect/callback?state=wrong&code=unused")
    assert response.status_code == 400
    assert client.post("/connect/unlink").status_code == 401


@pytest.mark.parametrize(
    "claims", [{"nonce": "wrong"}, {"aud": "wrong", "azp": "browser"}]
)
def test_callback_rejects_invalid_id_token(browser_setup, claims):
    client, _, _, login, _ = browser_setup
    assert login(client, **claims).status_code == 400
    assert client.post("/connect/unlink").status_code == 401


@pytest.mark.parametrize(
    "browser_setup", ["lists:read lists:write"], indirect=True
)
@pytest.mark.parametrize("root_path", ["", "/groceries"])
def test_debug_login_keeps_a_usable_access_token_after_linking(
    browser_setup, root_path
):
    client, store, _, login, _ = browser_setup
    assert client.post(f"{root_path}/docs").status_code == 401
    callback = login(client)
    assert callback.status_code == 303
    response = client.get(f"{root_path}/connect")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "private-refresh-token" not in response.text
    token = re.search(r"<textarea[^>]* readonly[^>]*>([^<]+)<", response.text)[
        1
    ]
    cookie = b64decode(callback.cookies["buymeapie_connect"].split(".")[0])
    assert token.encode() not in cookie
    token_id = loads(cookie)["test_token_id"]
    assert token.encode() not in store.path.read_bytes()
    assert (
        f'<form class="card test-token" method="post" action="{root_path}/docs"'
        in response.text
    )
    standard_docs = client.get(f"{root_path}/docs")
    assert standard_docs.status_code == 200
    assert f"{root_path}/openapi.json" in standard_docs.text
    assert token not in standard_docs.text

    fields = {"access_token": token, "csrf": csrf_from(response)}
    assert "Copy token" in response.text
    linked = client.post(
        f"{root_path}/connect",
        data={"csrf": fields["csrf"], "username": "alice", "pin": "0159"},
    )
    assert linked.url.path == f"{root_path}/connect"
    assert token in linked.text
    assert "Open Swagger UI" in linked.text
    assert (
        client.post(
            f"{root_path}/docs", data={**fields, "csrf": ""}
        ).status_code
        == 403
    )
    docs = client.post(f"{root_path}/docs", data=fields)
    assert docs.status_code == 200
    assert docs.url.path == f"{root_path}/docs"
    assert docs.url.query == b""
    assert docs.headers["cache-control"] == "no-store"
    assert "persistAuthorization: false" in docs.text
    assert f'"HTTPBearer", "{token}"' in docs.text
    assert f'url: "{root_path}/openapi.json"' in docs.text
    schema = client.get(f"{root_path}/openapi.json").json()
    assert "HTTPBearer" in schema["components"]["securitySchemes"]
    assert "/account" in schema["paths"]
    if root_path:
        assert {"url": root_path} in schema["servers"]
    else:
        assert "servers" not in schema

    bearer = {"Authorization": f"Bearer {token}"}
    assert client.get(f"{root_path}/account", headers=bearer).json() == {
        "linked": True
    }
    assert (
        client.delete(f"{root_path}/account", headers=bearer).status_code
        == 204
    )
    assert token in client.get(f"{root_path}/connect").text
    assert (
        client.post(
            f"{root_path}/connect/logout", data={"csrf": fields["csrf"]}
        ).status_code
        == 200
    )
    assert client.portal.call(store.get_test_token, token_id) is None
    assert login(client, "bob").status_code == 303
    another_session = client.get(f"{root_path}/connect")
    assert token not in another_session.text
    assert (
        client.post(
            f"{root_path}/docs",
            data={**fields, "csrf": csrf_from(another_session)},
        ).status_code
        == 403
    )


@pytest.mark.parametrize(
    "browser_setup", ["lists:read lists:write"], indirect=True
)
def test_expired_test_token_is_hidden(browser_setup, monkeypatch):
    client, _, _, login, _ = browser_setup
    assert login(client).status_code == 303
    assert "Copy token" in client.get("/connect").text
    monkeypatch.setattr("buymeapie_api.storage.time", lambda: time() + 301)
    page = client.get("/connect")
    assert "No account connected" in page.text
    assert "Copy token" not in page.text
    assert 'href="/docs"' in page.text and "Open Swagger UI" in page.text


@pytest.mark.parametrize("browser_setup", ["lists:read"], indirect=True)
def test_debug_login_does_not_display_token_without_write_scope(browser_setup):
    client, _, _, login, _ = browser_setup
    response = login(client)
    assert response.status_code == 422
    assert "usable API test token" in response.text
    assert "<textarea" not in response.text
    assert "No account connected" in client.get("/connect").text
