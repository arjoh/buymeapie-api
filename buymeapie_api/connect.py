import os
from dataclasses import dataclass, field
from pathlib import Path
from secrets import compare_digest, token_urlsafe
from time import time
from typing import Annotated
from urllib.parse import urlsplit

import httpx2
import jwt
from authlib.integrations.starlette_client import OAuth, OAuthError
from fastapi import APIRouter, FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from joserfc.errors import JoseError
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from .accounts import AccountInput, AccountLinks
from .auth import Identity, TokenValidator
from .upstream import UpstreamError

CONNECT = "/connect"
SESSION_MAX_AGE = 3600
HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; "
        "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
    ),
}
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


@dataclass(frozen=True)
class ConnectSettings:
    issuer: str
    client_id: str
    client_secret: str = field(repr=False)
    redirect_uri: str
    session_secret: str = field(repr=False)
    test_token_audience: str | None = None

    @classmethod
    def from_env(cls):
        names = (
            "CONNECT_OIDC_CLIENT_ID",
            "CONNECT_OIDC_CLIENT_SECRET",
            "CONNECT_REDIRECT_URI",
            "CONNECT_SESSION_SECRET",
        )
        values = [os.getenv(name) for name in names]
        if not any(values):
            return None
        if missing := [
            name for name, value in zip(names, values) if not value
        ]:
            raise ValueError(f"Missing connect settings: {', '.join(missing)}")
        settings = cls(
            os.environ["OIDC_ISSUER"],
            *values,
            test_token_audience=(
                os.environ["OIDC_AUDIENCE"]
                if os.getenv("CONNECT_SHOW_TEST_TOKEN", "").lower() == "true"
                else None
            ),
        )
        try:
            uri = urlsplit(settings.redirect_uri)
        except ValueError as exc:
            raise ValueError(
                "CONNECT_REDIRECT_URI must be a valid URL"
            ) from exc
        if (
            not uri.hostname
            or uri.username is not None
            or uri.query
            or uri.fragment
        ):
            raise ValueError(
                "CONNECT_REDIRECT_URI must have a hostname and no credentials, "
                "query string or fragment"
            )
        if uri.scheme != "https" and not (
            uri.scheme == "http"
            and uri.hostname in {"localhost", "127.0.0.1", "::1"}
        ):
            raise ValueError(
                "CONNECT_REDIRECT_URI must use HTTPS. HTTP is allowed on "
                "localhost, 127.0.0.1 and [::1]."
            )
        root_path = os.environ.get("UVICORN_ROOT_PATH", "")
        callback_path = f"{root_path}{CONNECT}/callback"
        if uri.path != callback_path:
            raise ValueError(
                f"CONNECT_REDIRECT_URI path must be exactly {callback_path!r} "
                f"with UVICORN_ROOT_PATH={root_path!r}"
            )
        if len(settings.session_secret) < 32:
            raise ValueError(
                "CONNECT_SESSION_SECRET must be at least 32 characters"
            )
        return settings


def add_connect_page(
    app: FastAPI,
    accounts: AccountLinks,
    settings: ConnectSettings,
    validator: TokenValidator,
    bearer_scheme: str,
):
    router = APIRouter(prefix=CONNECT, include_in_schema=False)

    @app.get("/", include_in_schema=False)
    def connect_home(request: Request):
        return RedirectResponse(
            request.url_for("show_connect").path, headers=HEADERS
        )

    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.session_secret,
        session_cookie="buymeapie_connect",
        max_age=SESSION_MAX_AGE,
        path="/",
        https_only=settings.redirect_uri.startswith("https:"),
    )
    oauth = OAuth()
    oidc = oauth.register(
        "connect",
        client_id=settings.client_id,
        client_secret=settings.client_secret,
        server_metadata_url=(
            f"{settings.issuer.rstrip('/')}/.well-known/openid-configuration"
        ),
        client_kwargs={"scope": "openid", "code_challenge_method": "S256"},
    )

    async def check_issuer():
        metadata = await oidc.load_server_metadata()
        if metadata.get("issuer") != settings.issuer:
            raise OAuthError(description="Unexpected OIDC issuer")

    def page(request: Request, identity=None, *, error=None, status=200):
        account = accounts.get(identity) if identity else None
        token_id = request.session.get("test_token_id")
        test_token = None
        if identity and settings.test_token_audience is not None and token_id:
            test_token = accounts.store.get_test_token(token_id)
        nonce = token_urlsafe(24) if test_token else None
        headers = HEADERS.copy()
        if nonce:
            headers[
                "Content-Security-Policy"
            ] += f"; script-src 'nonce-{nonce}'"
        return templates.TemplateResponse(
            request=request,
            name="connect.html",
            context={
                "signed_in": identity is not None,
                "username": account.username if account else None,
                "csrf": request.session.get("csrf"),
                "error": error,
                "test_token": test_token,
                "nonce": nonce,
            },
            status_code=status,
            headers=headers,
        )

    def identity_from_session(request: Request) -> Identity | None:
        if subject := request.session.get("subject"):
            return Identity(settings.issuer, subject)
        return None

    def form_identity(request: Request, csrf: str) -> Identity:
        identity = identity_from_session(request)
        if identity is None:
            raise HTTPException(401, "Sign in first", headers=HEADERS)
        if not compare_digest(request.session["csrf"].encode(), csrf.encode()):
            raise HTTPException(403, "Invalid form token", headers=HEADERS)
        return identity

    def validate_test_token(token: str | None, identity: Identity):
        if not token:
            raise HTTPException(422, "Missing API test token", headers=HEADERS)
        for scope in ("lists:read", "lists:write"):
            if validator.validate(token, scope) != identity:
                raise HTTPException(
                    403,
                    "API test token belongs to another account",
                    headers=HEADERS,
                )

    def store_test_token(request: Request, token: str, identity: Identity):
        validate_test_token(token, identity)
        claims = jwt.decode(token, options={"verify_signature": False})
        expires_at = min(int(claims["exp"]), int(time()) + SESSION_MAX_AGE)
        token_id = token_urlsafe(32)
        accounts.store.save_test_token(token_id, token, expires_at)
        request.session["test_token_id"] = token_id

    @router.get("")
    async def show_connect(request: Request):
        identity = identity_from_session(request)
        if identity is not None:
            return await run_in_threadpool(page, request, identity)
        try:
            await check_issuer()
            options = {}
            if settings.test_token_audience is not None:
                options = {
                    "resource": settings.test_token_audience,
                    "scope": "openid lists:read lists:write",
                }
            response = await oidc.authorize_redirect(
                request, settings.redirect_uri, **options
            )
        except OAuthError, httpx2.HTTPError, ValueError:
            return page(
                request,
                error="Could not reach the sign-in provider.",
                status=502,
            )
        response.headers.update(HEADERS)
        return response

    @router.get("/callback")
    async def sign_in(request: Request):
        try:
            await check_issuer()
            token = await oidc.authorize_access_token(
                request,
                claims_options={
                    "iss": {"value": settings.issuer},
                    "aud": {"values": [settings.client_id]},
                },
                leeway=30,
            )
            claims = token.get("userinfo", {})
            subject = claims.get("sub")
            if not isinstance(subject, str) or not subject:
                raise OAuthError(description="Missing OIDC identity")
        except OAuthError, JoseError, httpx2.HTTPError, ValueError:
            request.session.clear()
            return page(
                request, error="Sign-in failed. Please try again.", status=400
            )
        request.session.clear()
        request.session.update(subject=subject, csrf=token_urlsafe(32))
        if settings.test_token_audience is not None:
            identity = Identity(settings.issuer, subject)
            access_token = token.get("access_token")
            try:
                await run_in_threadpool(
                    store_test_token, request, access_token, identity
                )
            except HTTPException:
                return await run_in_threadpool(
                    page,
                    request,
                    identity,
                    status=422,
                    error="The provider did not return a usable API test token.",
                )
        return RedirectResponse(
            request.url_for("show_connect").path,
            status_code=303,
            headers=HEADERS,
        )

    @router.post("")
    def save_link(
        request: Request,
        csrf: Annotated[str, Form()] = "",
        username: Annotated[str, Form()] = "",
        pin: Annotated[str, Form()] = "",
    ):
        identity = form_identity(request, csrf)
        try:
            accounts.save(identity, AccountInput(username=username, pin=pin))
        except ValidationError:
            return page(
                request,
                identity,
                error="Enter a valid username and PIN.",
                status=422,
            )
        except UpstreamError as exc:
            return page(
                request, identity, error=exc.detail, status=exc.status_code
            )
        return RedirectResponse(
            request.url_for("show_connect").path,
            status_code=303,
            headers=HEADERS,
        )

    @router.post("/unlink")
    def unlink(request: Request, csrf: Annotated[str, Form()] = ""):
        accounts.remove(form_identity(request, csrf))
        return RedirectResponse(
            request.url_for("show_connect").path,
            status_code=303,
            headers=HEADERS,
        )

    @router.post("/logout")
    def sign_out(request: Request, csrf: Annotated[str, Form()] = ""):
        form_identity(request, csrf)
        if token_id := request.session.get("test_token_id"):
            accounts.store.remove_test_token(token_id)
        request.session.clear()
        return page(request)

    if settings.test_token_audience is not None:

        @app.post(app.docs_url, include_in_schema=False)
        def preauthorized_docs(
            request: Request,
            csrf: Annotated[str, Form()] = "",
            access_token: Annotated[str, Form()] = "",
        ):
            identity = form_identity(request, csrf)
            validate_test_token(access_token, identity)
            nonce = token_urlsafe(24)
            return templates.TemplateResponse(
                request=request,
                name="swagger.html",
                context={
                    "openapi_url": request.url_for("openapi").path,
                    "bearer_scheme": bearer_scheme,
                    "access_token": access_token,
                    "nonce": nonce,
                },
                headers={
                    **HEADERS,
                    "Content-Security-Policy": (
                        f"default-src 'none'; script-src 'nonce-{nonce}' https://cdn.jsdelivr.net; "
                        "style-src https://cdn.jsdelivr.net 'unsafe-inline'; "
                        "img-src data:; connect-src 'self'; "
                        "form-action 'none'; frame-ancestors 'none'; base-uri 'none'"
                    ),
                },
            )

    app.include_router(router)
