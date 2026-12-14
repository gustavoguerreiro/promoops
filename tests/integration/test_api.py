"""FastAPI app against real PostgreSQL; requests go through httpx.ASGITransport."""

from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops.api.app import create_api_app
from promoops.inventory.schemas import StockAvailabilityQuery
from promoops.inventory.service import InventoryService
from tests.conftest import JwksServer, TokenFactory, make_settings, make_validator

pytestmark = pytest.mark.docker

API_AUD = "promoops-api"
URL = "/api/v1/inventory/availability"


@pytest.fixture
async def api(
    database_url: str, session_factory: async_sessionmaker[AsyncSession], jwks: dict[str, Any]
) -> AsyncIterator[httpx.AsyncClient]:
    jwks_http = httpx.AsyncClient(transport=httpx.MockTransport(JwksServer(jwks).handler))
    app = create_api_app(
        make_settings(database_url),
        session_factory=session_factory,
        validator=make_validator(API_AUD, jwks_http),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api.test"
    ) as client:
        yield client
    await jwks_http.aclose()


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_health(api: httpx.AsyncClient) -> None:
    assert (await api.get("/health/live")).json() == {"status": "ok"}
    ready = await api.get("/health/ready")
    assert ready.status_code == 200 and ready.json()["checks"]["database"] == "ok"


async def test_api_availability_matches_service(
    api: httpx.AsyncClient, make_token: TokenFactory, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    resp = await api.get(
        URL, params={"sku": "MUG-200-WHT", "quantity": 3000}, headers=bearer(make_token(audience=API_AUD))
    )
    assert resp.status_code == 200
    direct = await InventoryService(session_factory, stale_after=timedelta(hours=24)).check_availability(
        StockAvailabilityQuery(sku="MUG-200-WHT", quantity=3000)
    )
    # Whole-model equality (review F-11): same service, same contract, same answer.
    assert resp.json() == direct.model_dump(mode="json")
    assert direct.status == "FULFILLABLE_SPLIT_SHIPMENT"


async def test_repeated_warehouse_filter(api: httpx.AsyncClient, make_token: TokenFactory) -> None:
    resp = await api.get(
        URL,
        params=[
            ("sku", "WB-100-BLUE"),
            ("quantity", "100"),
            ("warehouse_codes", "DAL-01"),
            ("warehouse_codes", "ATL-01"),
        ],
        headers=bearer(make_token(audience=API_AUD)),
    )
    assert resp.status_code == 200
    assert {w["warehouse_code"] for w in resp.json()["warehouses"]} == {"DAL-01", "ATL-01"}


async def test_missing_token_401_problem_json(api: httpx.AsyncClient) -> None:
    resp = await api.get(URL, params={"sku": "WB-100-BLUE", "quantity": 1})
    assert resp.status_code == 401
    assert resp.headers["content-type"].startswith("application/problem+json")
    assert resp.headers["www-authenticate"].startswith("Bearer")
    body = resp.json()
    assert body["correlation_id"] == resp.headers["x-correlation-id"]


async def test_mcp_audience_token_rejected_by_api(api: httpx.AsyncClient, make_token: TokenFactory) -> None:
    resp = await api.get(
        URL,
        params={"sku": "WB-100-BLUE", "quantity": 1},
        headers=bearer(make_token(audience="http://localhost:8101/mcp")),
    )
    assert resp.status_code == 401


async def test_missing_scope_403(api: httpx.AsyncClient, make_token: TokenFactory) -> None:
    resp = await api.get(
        URL,
        params={"sku": "WB-100-BLUE", "quantity": 1},
        headers=bearer(make_token(audience=API_AUD, scope="orders:read")),
    )
    assert resp.status_code == 403
    assert 'scope="inventory:read"' in resp.headers["www-authenticate"]


@pytest.mark.parametrize(
    "params",
    [
        {"sku": "WB-100' OR '1'='1", "quantity": 1},
        {"sku": "WB-100-BLUE", "quantity": 0},
        {"sku": "WB-100-BLUE"},
        {"sku": "WB-100-BLUE", "quantity": 1, "sql": "SELECT 1"},
    ],
)
async def test_invalid_parameters_422(
    api: httpx.AsyncClient, make_token: TokenFactory, params: dict[str, Any]
) -> None:
    resp = await api.get(URL, params=params, headers=bearer(make_token(audience=API_AUD)))
    assert resp.status_code == 422
    assert resp.json()["title"] == "INVALID_ARGUMENT"
    assert "SELECT" not in resp.text


@pytest.mark.parametrize(
    ("sku", "status", "code"), [("XX-999", 404, "SKU_NOT_FOUND"), ("WB-100-RED", 409, "SKU_DISCONTINUED")]
)
async def test_business_errors(
    api: httpx.AsyncClient, make_token: TokenFactory, sku: str, status: int, code: str
) -> None:
    resp = await api.get(
        URL, params={"sku": sku, "quantity": 1}, headers=bearer(make_token(audience=API_AUD))
    )
    assert resp.status_code == status and resp.json()["title"] == code


async def test_unexpected_error_is_opaque(
    database_url: str, jwks: dict[str, Any], make_token: TokenFactory
) -> None:
    class BrokenFactory:
        def __call__(self) -> Any:
            raise RuntimeError("connection to db-internal.example:5432 refused; SELECT secret FROM x")

    jwks_http = httpx.AsyncClient(transport=httpx.MockTransport(JwksServer(jwks).handler))
    app = create_api_app(
        make_settings(database_url),
        session_factory=BrokenFactory(),
        validator=make_validator(API_AUD, jwks_http),
    )  # type: ignore[arg-type]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://t"
    ) as c:
        resp = await c.get(
            URL, params={"sku": "WB-100-BLUE", "quantity": 1}, headers=bearer(make_token(audience=API_AUD))
        )
    assert resp.status_code == 500
    assert resp.json()["title"] == "INTERNAL_ERROR"
    assert "db-internal" not in resp.text and "SELECT" not in resp.text
    assert resp.json()["correlation_id"] == resp.headers["x-correlation-id"]


async def test_routing_errors_are_problem_json(api: httpx.AsyncClient) -> None:
    """Regression for review F-09: Starlette routing 404s used FastAPI's default JSON body."""
    resp = await api.get("/nope")
    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith("application/problem+json")
    assert resp.json()["correlation_id"] == resp.headers["x-correlation-id"]


async def test_oversized_bodies_are_refused_before_authentication(api: httpx.AsyncClient) -> None:
    """Review R7S-03: FastAPI parses a JSON body before it runs the auth dependency."""
    from promoops.api.app import API_MAX_BODY_BYTES

    big = b'{"question": "' + b"x" * API_MAX_BODY_BYTES + b'"}'
    declared = await api.post("/api/v1/agent/runs", content=big, headers={"content-type": "application/json"})
    assert declared.status_code == 413 and declared.json()["title"] == "PAYLOAD_TOO_LARGE"
    assert declared.headers["content-type"] == "application/problem+json"
    assert declared.headers.get("x-correlation-id")

    async def chunks() -> AsyncIterator[bytes]:  # no Content-Length: counted as it arrives
        for _ in range(API_MAX_BODY_BYTES // 4096 + 2):
            yield b"x" * 4096

    chunked = await api.post(
        "/api/v1/agent/runs", content=chunks(), headers={"content-type": "application/json"}
    )
    assert chunked.status_code == 413
    # A normal body still reaches authentication.
    small = await api.post("/api/v1/agent/runs", json={"question": "hello"})
    assert small.status_code in (401, 404)
