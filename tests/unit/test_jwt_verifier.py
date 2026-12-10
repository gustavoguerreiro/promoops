import base64
import hashlib
import hmac
import json
import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from promoops.security.jwt import JwksCache, TokenValidationError
from promoops.security.mcp_auth import McpJwtTokenVerifier
from tests.conftest import TEST_JWKS_URL, JwksServer, TokenFactory, make_validator

AUD = "http://localhost:8101/mcp"


async def reason(validator, token: str) -> str:  # type: ignore[no-untyped-def]
    with pytest.raises(TokenValidationError) as exc_info:
        await validator.validate(token)
    return exc_info.value.reason


async def test_valid_token_yields_principal(make_token: TokenFactory, jwks_http: httpx.AsyncClient) -> None:
    v = make_validator(AUD, jwks_http)
    p = await v.validate(make_token(audience=AUD, scope="inventory:read orders:read"))
    assert p.subject == "service-account-demo-agent"
    assert p.client_id == "promoops-demo-agent"
    assert p.scopes == frozenset({"inventory:read", "orders:read"})
    assert p.audience == AUD


async def test_audience_list_containing_ours_accepted(
    make_token: TokenFactory, jwks_http: httpx.AsyncClient
) -> None:
    v = make_validator(AUD, jwks_http)
    assert (await v.validate(make_token(audience=["promoops-api", AUD]))).audience == AUD


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"audience": "promoops-api"}, "wrong_audience"),
        ({"audience": None}, "missing_claim"),
        ({"audience": AUD, "issuer": "http://evil.test/realms/promoops"}, "wrong_issuer"),
        ({"audience": AUD, "expires_in": -120}, "expired"),
        ({"audience": AUD, "not_before": int(time.time()) + 600}, "not_yet_valid"),
        ({"audience": AUD, "drop": ("sub",)}, "missing_claim"),
        ({"audience": AUD, "kid": None}, "missing_kid"),
    ],
)
async def test_rejections(
    make_token: TokenFactory, jwks_http: httpx.AsyncClient, kwargs: dict[str, object], expected: str
) -> None:
    assert await reason(make_validator(AUD, jwks_http), make_token(**kwargs)) == expected


async def test_expiry_within_leeway_accepted(make_token: TokenFactory, jwks_http: httpx.AsyncClient) -> None:
    await make_validator(AUD, jwks_http).validate(make_token(audience=AUD, expires_in=-10))


async def test_signature_from_other_key_rejected(
    make_token: TokenFactory, jwks_http: httpx.AsyncClient
) -> None:
    attacker_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = make_token(audience=AUD, key=attacker_key)  # same kid, different key
    assert await reason(make_validator(AUD, jwks_http), token) == "bad_signature"


async def test_alg_none_rejected(jwks_http: httpx.AsyncClient) -> None:
    now = int(time.time())
    token = jwt.encode(
        {"iss": "x", "sub": "a", "aud": AUD, "iat": now, "exp": now + 60},
        key=None,
        algorithm="none",
        headers={"kid": "test-key-1"},
    )
    assert await reason(make_validator(AUD, jwks_http), token) == "disallowed_algorithm"


async def test_hs256_key_confusion_rejected(
    rsa_key: rsa.RSAPrivateKey, make_token: TokenFactory, jwks_http: httpx.AsyncClient
) -> None:
    # Classic attack: sign with HMAC using the server's *public* key as the shared secret.
    public_pem = rsa_key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    token = _forge_hs256(public_pem, int(time.time()))
    assert await reason(make_validator(AUD, jwks_http), token) == "disallowed_algorithm"


def _forge_hs256(secret: bytes, now: int) -> str:
    """Hand-rolled HS256 JWT: PyJWT itself refuses to use a PEM public key as an HMAC secret."""

    def b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    header = b64(json.dumps({"alg": "HS256", "typ": "JWT", "kid": "test-key-1"}).encode())
    payload = b64(json.dumps({"iss": "x", "sub": "a", "aud": AUD, "iat": now, "exp": now + 60}).encode())
    signature = hmac.new(secret, f"{header}.{payload}".encode(), hashlib.sha256).digest()
    return f"{header}.{payload}.{b64(signature)}"


async def test_malformed_token(jwks_http: httpx.AsyncClient) -> None:
    assert await reason(make_validator(AUD, jwks_http), "not-a-jwt") == "malformed"


async def test_unknown_kid_refresh_is_rate_limited(
    make_token: TokenFactory, jwks_server: JwksServer, jwks_http: httpx.AsyncClient
) -> None:
    v = make_validator(AUD, jwks_http, min_refresh_interval_seconds=30)
    await v.validate(make_token(audience=AUD))
    assert jwks_server.fetches == 1
    for _ in range(25):
        assert await reason(v, make_token(audience=AUD, kid="attacker-kid")) == "unknown_kid"
    # One initial fetch; the flood of unknown kids triggers no further fetches within the interval.
    assert jwks_server.fetches == 1


async def test_cache_ttl_triggers_refresh(make_token: TokenFactory, jwks_server: JwksServer) -> None:
    clock = [1000.0]
    cache = JwksCache(
        TEST_JWKS_URL,
        httpx.AsyncClient(transport=httpx.MockTransport(jwks_server.handler)),
        ttl_seconds=600,
        min_refresh_interval_seconds=30,
        clock=lambda: clock[0],
    )
    await cache.get_key("test-key-1")
    clock[0] += 601
    await cache.get_key("test-key-1")
    assert jwks_server.fetches == 2


async def test_jwks_outage_keeps_last_known_keys(make_token: TokenFactory, jwks_server: JwksServer) -> None:
    clock = [1000.0]
    cache = JwksCache(
        TEST_JWKS_URL,
        httpx.AsyncClient(transport=httpx.MockTransport(jwks_server.handler)),
        ttl_seconds=600,
        min_refresh_interval_seconds=30,
        clock=lambda: clock[0],
    )
    await cache.get_key("test-key-1")
    jwks_server.fail = True
    clock[0] += 601
    assert (await cache.get_key("test-key-1")).key_id == "test-key-1"


async def test_jwks_unavailable_from_start(make_token: TokenFactory, jwks_server: JwksServer) -> None:
    jwks_server.fail = True
    v = make_validator(AUD, httpx.AsyncClient(transport=httpx.MockTransport(jwks_server.handler)))
    assert await reason(v, make_token(audience=AUD)) == "jwks_unavailable"


async def test_mcp_adapter_maps_principal(make_token: TokenFactory, jwks_http: httpx.AsyncClient) -> None:
    verifier = McpJwtTokenVerifier(make_validator(AUD, jwks_http))
    access = await verifier.verify_token(make_token(audience=AUD))
    assert access is not None
    assert access.resource == AUD
    assert access.scopes == ["inventory:read"]
    assert access.subject == "service-account-demo-agent"
    assert await verifier.verify_token(make_token(audience="promoops-api")) is None


async def test_adapter_reports_token_audience_not_configured_audience() -> None:
    """Regression (docs/reviews/phase-1-review.md, F-01): AccessToken.resource must come from the token's
    own `aud`, otherwise the SDK's validate_token_resource check can never fail and is not independent."""
    from promoops.security.jwt import Principal

    class LaxValidator:
        audience = AUD

        async def validate(self, token: str) -> Principal:
            return Principal(
                subject="s",
                client_id="c",
                scopes=frozenset({"inventory:read"}),
                issuer="i",
                audience=AUD,
                token_audiences=("http://elsewhere/mcp",),
                expires_at=0,
                claims={},
            )

    access = await McpJwtTokenVerifier(LaxValidator()).verify_token("t")  # type: ignore[arg-type]
    assert access is not None and access.resource == "http://elsewhere/mcp"


@pytest.mark.parametrize("token_type", ["ID", "Refresh", "Logout", ""])
async def test_non_access_token_types_rejected(
    make_token: TokenFactory, jwks_http: httpx.AsyncClient, token_type: str
) -> None:
    """Regression for security review L-4: an RS256 ID token with our aud must not work as an access token."""
    assert await reason(make_validator(AUD, jwks_http), make_token(audience=AUD, token_type=token_type)) == (
        "wrong_token_type"
    )


async def test_exclusive_audience_rejects_multi_resource_tokens(
    make_token: TokenFactory, jwks_http: httpx.AsyncClient
) -> None:
    """Regression for review R2a-03: a token audienced for two MCP servers must not work on either."""
    v = make_validator(AUD, jwks_http, exclusive_audience=True)
    await v.validate(make_token(audience=AUD))
    await v.validate(make_token(audience=[AUD]))
    assert (
        await reason(v, make_token(audience=[AUD, "http://localhost:8102/mcp"])) == "audience_not_exclusive"
    )
