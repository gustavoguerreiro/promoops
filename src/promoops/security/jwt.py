"""Local validation of RS256 access tokens issued by the OIDC provider (Keycloak).

Design notes (see ADR-0004):
- Only RS256 is accepted. The algorithm comes from our allow-list, never from the token header,
  which blocks ``alg: none`` and HS256 key-confusion attacks.
- Keys come from a pinned JWKS URL. An unknown ``kid`` triggers at most one refresh per
  ``min_refresh_interval``, so a flood of forged tokens cannot hammer the IdP.
- Audience is mandatory. A token minted for another resource is rejected (no token passthrough).
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
import jwt
from jwt import PyJWK, PyJWKSet

logger = logging.getLogger(__name__)

ALLOWED_ALGORITHMS = ("RS256",)


class TokenValidationError(Exception):
    """Raised when a token is not acceptable. ``reason`` is a stable, log-safe code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Principal:
    subject: str
    client_id: str
    scopes: frozenset[str]
    issuer: str
    audience: str
    # The `aud` values exactly as they appear in the token (str or list normalized to a tuple).
    token_audiences: tuple[str, ...]
    expires_at: int
    claims: dict[str, Any] = field(repr=False, compare=False)


class JwksCache:
    """Caches the signing keys of one issuer."""

    def __init__(
        self,
        jwks_url: str,
        http_client: httpx.AsyncClient,
        *,
        ttl_seconds: float = 600,
        min_refresh_interval_seconds: float = 30,
        clock: Any = time.monotonic,
    ) -> None:
        self._url = jwks_url
        self._http = http_client
        self._ttl = ttl_seconds
        self._min_refresh = min_refresh_interval_seconds
        self._clock = clock
        self._keys: dict[str, PyJWK] = {}
        self._fetched_at: float | None = None
        self._last_attempt_at: float | None = None
        self._lock = asyncio.Lock()

    async def get_key(self, kid: str) -> PyJWK:
        expired = self._fetched_at is None or self._clock() - self._fetched_at > self._ttl
        if expired or kid not in self._keys:
            await self._refresh()
        if kid in self._keys:
            return self._keys[kid]
        if not self._keys:
            raise TokenValidationError("jwks_unavailable")
        raise TokenValidationError("unknown_kid")

    async def _refresh(self) -> None:
        async with self._lock:
            now = self._clock()
            # Every fetch attempt (successful or not) is rate limited, so neither a flood of unknown
            # kids nor an IdP outage turns into a request storm against the IdP.
            if self._last_attempt_at is not None and now - self._last_attempt_at < self._min_refresh:
                return
            self._last_attempt_at = now
            try:
                response = await self._http.get(self._url, timeout=5.0)
                response.raise_for_status()
                jwk_set = PyJWKSet.from_dict(response.json())
            except (httpx.HTTPError, ValueError, jwt.PyJWKSetError) as exc:
                # Keep serving previously fetched keys: signing keys rotate rarely, and failing
                # closed on every transient IdP blip would take all services down with it.
                logger.error("jwks_fetch_failed", extra={"error_type": type(exc).__name__})
                return
            self._keys = {
                k.key_id: k
                for k in jwk_set.keys
                if k.key_id and k.key_type == "RSA" and k.public_key_use in (None, "sig")
            }
            self._fetched_at = now


class JwtValidator:
    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        jwks: JwksCache,
        leeway_seconds: int = 30,
        required_token_type: str | None = "Bearer",  # noqa: S107  # a token *type*, not a secret
        exclusive_audience: bool = False,
    ) -> None:
        self._issuer = issuer
        self._audience = audience
        self._jwks = jwks
        self._leeway = leeway_seconds
        # Keycloak marks access tokens `typ: "Bearer"` (ID tokens "ID", refresh "Refresh"). Requiring it
        # stops other RS256-signed token types from being used as access tokens (security review L-4).
        self._required_token_type = required_token_type
        # MCP servers require `aud` to be exactly themselves: a token audienced for several resource servers
        # could be replayed from one to another (review R2a-03, ADR-0004).
        self._exclusive_audience = exclusive_audience

    @property
    def audience(self) -> str:
        return self._audience

    async def validate(self, token: str) -> Principal:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.InvalidTokenError:
            raise TokenValidationError("malformed") from None
        if header.get("alg") not in ALLOWED_ALGORITHMS:
            raise TokenValidationError("disallowed_algorithm")
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            raise TokenValidationError("missing_kid")
        key = await self._jwks.get_key(kid)
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                key=key.key,
                algorithms=list(ALLOWED_ALGORITHMS),
                audience=self._audience,
                issuer=self._issuer,
                leeway=self._leeway,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.ExpiredSignatureError:
            raise TokenValidationError("expired") from None
        except jwt.ImmatureSignatureError:
            raise TokenValidationError("not_yet_valid") from None
        except jwt.InvalidAudienceError:
            raise TokenValidationError("wrong_audience") from None
        except jwt.InvalidIssuerError:
            raise TokenValidationError("wrong_issuer") from None
        except jwt.InvalidSignatureError:
            raise TokenValidationError("bad_signature") from None
        except jwt.MissingRequiredClaimError:
            raise TokenValidationError("missing_claim") from None
        except jwt.InvalidTokenError:
            raise TokenValidationError("invalid") from None

        if self._required_token_type is not None and claims.get("typ") != self._required_token_type:
            raise TokenValidationError("wrong_token_type")

        scope_claim = claims.get("scope", "")
        scopes = frozenset(scope_claim.split()) if isinstance(scope_claim, str) else frozenset()
        client_id = claims.get("azp") or claims.get("client_id") or ""
        raw_aud = claims.get("aud")
        token_audiences = (raw_aud,) if isinstance(raw_aud, str) else tuple(str(a) for a in raw_aud or ())
        if self._exclusive_audience and token_audiences != (self._audience,):
            raise TokenValidationError("audience_not_exclusive")
        return Principal(
            subject=str(claims["sub"]),
            client_id=str(client_id),
            scopes=scopes,
            issuer=str(claims["iss"]),
            audience=self._audience,
            token_audiences=token_audiences,
            expires_at=int(claims["exp"]),
            claims=claims,
        )
