"""Shared fixtures.

- RSA key pair + JWKS + token minting: tokens are really signed and really verified. Only the JWKS
  *network fetch* is replaced by an httpx MockTransport (TEST_STRATEGY.md, "Tokens in tests").
- PostgreSQL: a real postgres:17 container via Testcontainers, migrated with Alembic and seeded.
"""

import asyncio
import base64
import shutil
import socket
import subprocess
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import jwt
import pytest
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from promoops.config import Settings
from promoops.db.session import create_engine, create_session_factory
from promoops.security.jwt import JwksCache, JwtValidator

TEST_ISSUER = "http://idp.test/realms/promoops"
TEST_JWKS_URL = "http://idp.test/realms/promoops/protocol/openid-connect/certs"
TEST_KID = "test-key-1"


def _b64(n: int) -> str:
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


@pytest.fixture(scope="session")
def rsa_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="session")
def jwks(rsa_key: rsa.RSAPrivateKey) -> dict[str, Any]:
    numbers = rsa_key.public_key().public_numbers()
    return {
        "keys": [
            {
                "kty": "RSA",
                "kid": TEST_KID,
                "use": "sig",
                "alg": "RS256",
                "n": _b64(numbers.n),
                "e": _b64(numbers.e),
            }
        ]
    }


class JwksServer:
    """Counts fetches so tests can assert the refresh rate limit."""

    def __init__(self, jwks: dict[str, Any]) -> None:
        self.jwks = jwks
        self.fetches = 0
        self.fail = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.fetches += 1
        if self.fail:
            return httpx.Response(503)
        if str(request.url) != TEST_JWKS_URL:
            return httpx.Response(404)
        return httpx.Response(200, json=self.jwks)


@pytest.fixture
def jwks_server(jwks: dict[str, Any]) -> JwksServer:
    return JwksServer(jwks)


@pytest.fixture
def jwks_http(jwks_server: JwksServer) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(jwks_server.handler))


TokenFactory = Callable[..., str]


@pytest.fixture(scope="session")
def make_token(rsa_key: rsa.RSAPrivateKey) -> TokenFactory:
    def factory(
        *,
        audience: str | list[str] | None,
        scope: str = "inventory:read",
        issuer: str = TEST_ISSUER,
        subject: str = "service-account-demo-agent",
        expires_in: int = 300,
        not_before: int | None = None,
        kid: str | None = TEST_KID,
        key: Any = None,
        algorithm: str = "RS256",
        drop: tuple[str, ...] = (),
        token_type: str = "Bearer",  # noqa: S107
        azp: str = "promoops-demo-agent",
    ) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": issuer,
            "sub": subject,
            "aud": audience,
            "iat": now,
            "exp": now + expires_in,
            "azp": azp,
            "scope": scope,
            "jti": str(uuid.uuid4()),
            "typ": token_type,
        }
        if audience is None:
            claims.pop("aud")
        if not_before is not None:
            claims["nbf"] = not_before
        for name in drop:
            claims.pop(name, None)
        headers = {"kid": kid} if kid else {}
        return jwt.encode(claims, key if key is not None else rsa_key, algorithm=algorithm, headers=headers)

    return factory


def make_validator(
    audience: str, http: httpx.AsyncClient, *, exclusive_audience: bool = False, **kwargs: Any
) -> JwtValidator:
    return JwtValidator(
        issuer=TEST_ISSUER,
        audience=audience,
        jwks=JwksCache(TEST_JWKS_URL, http, **kwargs),
        leeway_seconds=30,
        exclusive_audience=exclusive_audience,
    )


# --------------------------------------------------------------------------------------- database


def _docker_available() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        probe = subprocess.run(["docker", "info"], capture_output=True, timeout=20, check=False)  # noqa: S607
        return probe.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    if not _docker_available():
        pytest.skip("Docker daemon not available: PostgreSQL-backed tests skipped (not passed).")
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer("postgres:17-alpine", driver="asyncpg") as pg:
        url = pg.get_connection_url()
        _run_migrations(url)
        yield url


def _run_migrations(url: str) -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config("alembic.ini")
    cfg.attributes["database_url"] = url
    # env.py uses asyncio.run(); run it on a separate thread so it never collides with pytest's loop.
    errors: list[BaseException] = []

    def target() -> None:
        try:
            command.upgrade(cfg, "head")
        except BaseException as exc:  # noqa: BLE001  # re-raised on the main thread below
            errors.append(exc)

    thread = threading.Thread(target=target)
    thread.start()
    thread.join()
    if errors:
        raise errors[0]


@pytest.fixture(scope="session")
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    eng = create_engine(database_url, statement_timeout_ms=2000)
    yield eng
    await eng.dispose()


@pytest.fixture(scope="session")
async def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    from datetime import UTC, datetime

    from promoops.db.seed import seed, seed_assets, seed_assignments

    factory = create_session_factory(engine)
    await seed(factory)
    await seed_assets(factory, now=datetime.now(UTC))
    await seed_assignments(factory)
    return factory


def make_settings(database_url: str, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": database_url,
        "oidc_issuer": TEST_ISSUER,
        "oidc_jwks_url": TEST_JWKS_URL,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


# ------------------------------------------------------------------------------ legacy ERP simulator

ERP_TEST_USER = "promoops-orders"
ERP_TEST_PASSWORD = "test-erp-password"
REPO_ROOT = Path(__file__).resolve().parents[1]
ERP_WSDL = REPO_ROOT / "contracts" / "legacy-erp" / "LegacyErpOrderService.wsdl"
ERP_SCHEMA_SQL = REPO_ROOT / "database" / "legacy-schema" / "001_legacy_erp.sql"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@asynccontextmanager
async def serve_app(app: Any, port: int, *, graceful_seconds: int = 1) -> AsyncIterator[str]:
    """Run an ASGI app with uvicorn on a loopback port for the duration of the context."""
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_config=None,
            lifespan="on",
            timeout_graceful_shutdown=graceful_seconds,
        )
    )
    task = asyncio.create_task(server.serve())
    for _ in range(300):
        if server.started:
            break
        if task.done():
            task.result()  # surface startup errors
        await asyncio.sleep(0.05)
    assert server.started, "uvicorn did not start"
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


@pytest.fixture(scope="session")
async def erp_dsn(database_url: str) -> str:
    """A separate database for the legacy ERP inside the test Postgres container (the app never uses it)."""
    import asyncpg

    admin_dsn = database_url.replace("postgresql+asyncpg://", "postgresql://")
    conn = await asyncpg.connect(admin_dsn)
    try:
        exists = await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = 'legacy_erp_test'")
        if not exists:
            await conn.execute("CREATE DATABASE legacy_erp_test")
    finally:
        await conn.close()
    return admin_dsn.rsplit("/", 1)[0] + "/legacy_erp_test"


@pytest.fixture(scope="session")
async def erp_url(erp_dsn: str) -> AsyncIterator[str]:
    import asyncpg
    from legacy_erp_sim.app import SimConfig, create_app
    from legacy_erp_sim.seed import seed as seed_erp

    app = create_app(
        SimConfig(
            database_dsn=erp_dsn,
            username=ERP_TEST_USER,
            password=ERP_TEST_PASSWORD,
            wsdl_path=ERP_WSDL,
            schema_sql_path=ERP_SCHEMA_SQL,
        )
    )
    async with serve_app(app, free_port()) as base:  # lifespan applies the legacy DDL
        conn = await asyncpg.connect(erp_dsn)
        try:
            await seed_erp(conn)
        finally:
            await conn.close()
        yield f"{base}/erp/OrderService"


# ------------------------------------------------------------------------------------ carrier simulator

CARRIER_TEST_KEY = "test-carrier-api-key"


@pytest.fixture(scope="session")
async def carrier_url() -> AsyncIterator[str]:
    from carrier_sim.app import SimConfig as CarrierSimConfig
    from carrier_sim.app import create_app as create_carrier_app

    app = create_carrier_app(CarrierSimConfig(api_key=CARRIER_TEST_KEY, rate_per_second=1000, burst=1000))
    async with serve_app(app, free_port()) as base:
        yield base


# ------------------------------------------------------------------------------- catalog GraphQL simulator

CATALOG_TEST_KEY = "test-catalog-api-key"


@pytest.fixture(scope="session")
async def catalog_url() -> AsyncIterator[str]:
    from catalog_sim.app import SimConfig as CatalogSimConfig
    from catalog_sim.app import create_app as create_catalog_app

    async with serve_app(create_catalog_app(CatalogSimConfig(api_key=CATALOG_TEST_KEY)), free_port()) as base:
        yield f"{base}/graphql"


# ------------------------------------------------------------------- object storage (SeaweedFS, ADR-0008)

STORAGE_ADMIN = ("admin-test-ak", "admin-test-sk")
STORAGE_APP = ("app-test-ak", "app-test-sk")
SEAWEEDFS_IMAGE = "chrislusf/seaweedfs:4.57"


IDENTITY_TEMPLATE = REPO_ROOT / "infrastructure" / "object-storage" / "s3-identities.json.tmpl"
# The same flags compose uses: only the S3 gateway listens beyond loopback (review R2d-01).
SEAWEEDFS_ARGS = "-dir=/data -ip=127.0.0.1 -ip.bind=127.0.0.1 -s3 -s3.port=8333 -s3.ip.bind=0.0.0.0 -s3.config=/tmp/s3.json"


def seaweedfs_identities(admin: tuple[str, str], app: tuple[str, str]) -> str:
    """Render the *same* template compose uses, so tests exercise the real identity configuration (R2d-05)."""
    return IDENTITY_TEMPLATE.read_text(encoding="utf-8").strip() % (admin[0], admin[1], app[0], app[1])


@pytest.fixture(scope="session")
def storage_endpoint(database_url: str) -> Iterator[str]:
    """Real SeaweedFS S3 gateway with the same identity model as compose, seeded via the admin identity."""
    from testcontainers.core.container import DockerContainer

    from promoops.ops.storage_seed import seed as seed_storage

    config = seaweedfs_identities(STORAGE_ADMIN, STORAGE_APP)
    script = f"printf '%s' '{config}' > /tmp/s3.json && exec weed server {SEAWEEDFS_ARGS}"
    container = (
        DockerContainer(SEAWEEDFS_IMAGE)
        .with_kwargs(entrypoint=["/bin/sh", "-c"])
        .with_command([script])
        .with_exposed_ports(8333)
    )
    with container:
        endpoint = f"http://{container.get_container_host_ip()}:{container.get_exposed_port(8333)}"
        seed_storage(endpoint, *STORAGE_ADMIN, retries=60)
        yield endpoint


def make_storage(endpoint: str, credentials: tuple[str, str] = STORAGE_APP) -> Any:
    from pydantic import SecretStr

    from promoops.catalog.asset_registry import BUCKET
    from promoops.integrations.object_storage import ObjectStorage

    return ObjectStorage(internal_endpoint=endpoint, public_endpoint=endpoint, access_key=credentials[0],
                         secret_key=SecretStr(credentials[1]), bucket=BUCKET)  # fmt: skip
