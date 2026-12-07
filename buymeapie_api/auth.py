from dataclasses import dataclass

import jwt
from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool


@dataclass(frozen=True)
class Identity:
    issuer: str
    subject: str


class TokenValidator:
    def __init__(self, issuer: str, audience: str, jwks_url: str):
        self.issuer = issuer
        self.audience = audience
        self.keys = jwt.PyJWKClient(jwks_url, timeout=5)

    async def validate(self, token: str, permission: str) -> Identity:
        try:
            if jwt.get_unverified_header(token).get("typ") not in {
                "at+jwt",
                "application/at+jwt",
            }:
                raise jwt.InvalidTokenError("Expected an access token")
            key = await run_in_threadpool(
                self.keys.get_signing_key_from_jwt, token
            )
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                audience=self.audience,
                issuer=self.issuer,
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
            if not claims["sub"]:
                raise jwt.InvalidTokenError("Missing subject")
        except jwt.PyJWKClientConnectionError:
            raise HTTPException(503, "Identity provider unavailable") from None
        except jwt.PyJWTError:
            raise HTTPException(
                401,
                "Invalid access token",
                headers={"WWW-Authenticate": "Bearer"},
            ) from None

        scopes = claims.get("scope")
        if not isinstance(scopes, str) or permission not in scopes.split():
            raise HTTPException(403, f"Missing permission: {permission}")
        return Identity(claims["iss"], claims["sub"])
