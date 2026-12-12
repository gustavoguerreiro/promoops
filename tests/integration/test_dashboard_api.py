"""Dashboard read API (spec 5, FR-5-5, FR-5-7) against real PostgreSQL. Authorization is the subject:
human tokens only, one scope per page, alert visibility by scope."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops.api.app import DashboardDeps, create_api_app
from promoops.cache import ReadThroughCache
from promoops.dashboard.queries import DashboardQueries
from promoops.db.models import JobExecution
from promoops.monitoring.jobs import sync_alerts
from promoops.monitoring.rules import AlertCandidate
from promoops.orders.domain import DelayReason, Lifecycle, OrderNotFoundError
from promoops.orders.schemas import OpenOrdersResult, OpenOrderView
from tests.conftest import JwksServer, TokenFactory, make_settings, make_validator
from tests.unit.test_cache import FakeRedis

pytestmark = pytest.mark.docker

API_AUD = "promoops-api"
ORIGIN = "http://localhost:5180"


def open_order(po: str, fo: str, **over: Any) -> OpenOrderView:
    base: dict[str, Any] = {
        "purchase_order_number": po,
        "factory_order_number": fo,
        "status_code": 60,
        "lifecycle": Lifecycle.IN_PRODUCTION,
        "expected_ship_date": date(2026, 12, 14),
        "expected_delivery_date": date(2026, 12, 17),
        "requested_in_hands_date": date(2026, 12, 18),
        "days_late": 0,
        "delay_reasons": [],
        "is_delayed": False,
        "at_risk": False,
    }
    return OpenOrderView(**(base | over))


class FakeOrders:
    def __init__(self) -> None:
        self.list_calls = 0

    async def list_open_orders(self) -> OpenOrdersResult:
        self.list_calls += 1
        return OpenOrdersResult(
            as_of_business_date=date(2026, 12, 11),
            orders=[
                open_order("PO-10245", "F0010245"),
                open_order(
                    "PO-10247",
                    "F0010248",
                    is_delayed=True,
                    days_late=5,
                    delay_reasons=[DelayReason.SHIP_DATE_PASSED],
                    lifecycle=Lifecycle.ON_HOLD,
                ),
                open_order("PO-10253", "F0010254", at_risk=True, expected_delivery_date=date(2026, 12, 20)),
            ],
            orders_scanned=3,
            truncated=False,
            source_system="legacy-erp-soap",
            retrieved_at=datetime(2026, 12, 11, 12, 0, tzinfo=UTC),
        )

    async def get_order_status(self, po: str) -> Any:
        raise OrderNotFoundError(f"No order {po}.")

    async def get_purchase_order(self, po: str) -> Any:
        raise OrderNotFoundError(f"No order {po}.")


@pytest.fixture
async def ctx(
    database_url: str, session_factory: async_sessionmaker[AsyncSession], jwks: dict[str, Any]
) -> AsyncIterator[tuple[httpx.AsyncClient, FakeOrders]]:
    jwks_http = httpx.AsyncClient(transport=httpx.MockTransport(JwksServer(jwks).handler))
    orders = FakeOrders()
    app = create_api_app(
        make_settings(database_url, dashboard_origins=[ORIGIN]),
        session_factory=session_factory,
        validator=make_validator(API_AUD, jwks_http),
        dashboard=DashboardDeps(
            queries=DashboardQueries(session_factory),
            cache=ReadThroughCache(FakeRedis()),
            orders=orders,  # type: ignore[arg-type]
        ),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api.test"
    ) as client:
        yield client, orders
    await jwks_http.aclose()


def human(
    make_token: TokenFactory, scope: str, *, azp: str = "promoops-web", sub: str | None = None
) -> dict[str, str]:
    token = make_token(audience=API_AUD, scope=scope, azp=azp, subject=sub or str(uuid.uuid4()))
    return {"Authorization": f"Bearer {token}"}


ALL = "agent:run inventory:read orders:read logistics:read orders:approve audit:read"
WAREHOUSE = "agent:run inventory:read logistics:read"


async def test_me_lists_pages_from_scopes(
    ctx: tuple[httpx.AsyncClient, FakeOrders], make_token: TokenFactory
) -> None:
    api, _ = ctx
    body = (await api.get("/api/v1/me", headers=human(make_token, WAREHOUSE))).json()
    assert body["pages"] == {
        "inventory": True,
        "orders": False,
        "shipments": True,
        "assistant": True,
        "approvals": False,
        "audit": False,
        "llm_usage": False,
    }
    assert body["synthetic_data"] is True


@pytest.mark.parametrize(
    "path", ["/api/v1/me", "/api/v1/overview", "/api/v1/integrations", "/api/v1/jobs", "/api/v1/alerts"]
)
async def test_machine_tokens_are_refused(
    ctx: tuple[httpx.AsyncClient, FakeOrders], make_token: TokenFactory, path: str
) -> None:
    api, _ = ctx
    resp = await api.get(path, headers=human(make_token, ALL, azp="promoops-demo-agent"))
    assert resp.status_code == 403 and resp.json()["title"] == "HUMAN_TOKEN_REQUIRED"


async def test_missing_token_is_401(ctx: tuple[httpx.AsyncClient, FakeOrders]) -> None:
    api, _ = ctx
    assert (await api.get("/api/v1/overview")).status_code == 401


@pytest.mark.parametrize(
    ("path", "scope"),
    [
        ("/api/v1/inventory/levels", "inventory:read"),
        ("/api/v1/orders", "orders:read"),
        ("/api/v1/orders/PO-10245", "orders:read"),
        ("/api/v1/shipments/PZ0000000001", "logistics:read"),
        ("/api/v1/agent/history", "agent:run"),
        ("/api/v1/me/customers", "agent:run"),
        ("/api/v1/audit/tool-invocations", "audit:read"),
        ("/api/v1/audit/decisions", "audit:read"),
        ("/api/v1/llm-usage", "audit:read"),
    ],
)
async def test_each_page_requires_its_scope(
    ctx: tuple[httpx.AsyncClient, FakeOrders], make_token: TokenFactory, path: str, scope: str
) -> None:
    api, _ = ctx
    others = " ".join(s for s in ALL.split() if s != scope)
    resp = await api.get(path, headers=human(make_token, others))
    assert resp.status_code == 403
    assert f'scope="{scope}"' in resp.headers["www-authenticate"]


async def test_alert_visibility_follows_scopes(
    ctx: tuple[httpx.AsyncClient, FakeOrders],
    make_token: TokenFactory,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    api, _ = ctx
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    for job, kind in [("monitor_orders", "ORDER_DELAYED"), ("monitor_inventory", "LOW_STOCK")]:
        await sync_alerts(
            session_factory,
            source_job=f"{job}_{tag}",
            kinds={kind},
            now=now,
            candidates=[
                AlertCandidate(
                    kind=kind, severity="WARNING", dedupe_key=f"{kind}:{tag}", subject=tag, message=tag
                )
            ],
        )
    warehouse = {
        a["kind"] for a in (await api.get("/api/v1/alerts", headers=human(make_token, WAREHOUSE))).json()
    }
    manager = {a["kind"] for a in (await api.get("/api/v1/alerts", headers=human(make_token, ALL))).json()}
    assert "LOW_STOCK" in warehouse and "ORDER_DELAYED" not in warehouse
    assert {"LOW_STOCK", "ORDER_DELAYED"} <= manager
    overview = (await api.get("/api/v1/overview", headers=human(make_token, WAREHOUSE))).json()
    assert overview["orders"] is None and overview["approvals"] is None and overview["inventory"] is not None
    assert all(a["kind"] not in {"ORDER_DELAYED", "ORDER_AT_RISK"} for a in overview["recent_alerts"])


async def test_inventory_levels_filters_and_rejects_unsafe_search(
    ctx: tuple[httpx.AsyncClient, FakeOrders], make_token: TokenFactory
) -> None:
    api, _ = ctx
    h = human(make_token, "inventory:read")
    mugs = (await api.get("/api/v1/inventory/levels", params={"search": "MUG-200"}, headers=h)).json()
    assert mugs["levels"] and all(lvl["sku"].startswith("MUG-200") for lvl in mugs["levels"])
    low = (await api.get("/api/v1/inventory/levels", params={"low_stock_only": "true"}, headers=h)).json()
    assert low["levels"] and all(lvl["below_safety_stock"] for lvl in low["levels"])
    dal = (await api.get("/api/v1/inventory/levels", params={"warehouse": "DAL-01"}, headers=h)).json()
    assert {lvl["warehouse_code"] for lvl in dal["levels"]} == {"DAL-01"}
    for bad in ({"search": "%' OR 1=1 --"}, {"warehouse": "dal-01"}, {"search": "x" * 41}):
        assert (await api.get("/api/v1/inventory/levels", params=bad, headers=h)).status_code == 422


async def test_orders_list_filters_and_is_cached(
    ctx: tuple[httpx.AsyncClient, FakeOrders], make_token: TokenFactory
) -> None:
    api, orders = ctx
    h = human(make_token, "orders:read")
    every = (await api.get("/api/v1/orders", headers=h)).json()
    assert [o["purchase_order_number"] for o in every["orders"]] == ["PO-10245", "PO-10247", "PO-10253"]
    delayed = (await api.get("/api/v1/orders", params={"filter": "delayed"}, headers=h)).json()
    assert [o["purchase_order_number"] for o in delayed["orders"]] == ["PO-10247"]
    risk = (await api.get("/api/v1/orders", params={"filter": "at_risk"}, headers=h)).json()
    assert [o["purchase_order_number"] for o in risk["orders"]] == ["PO-10253"]
    found = (await api.get("/api/v1/orders", params={"search": "f0010248"}, headers=h)).json()
    assert [o["factory_order_number"] for o in found["orders"]] == ["F0010248"]
    # Four reads, one ERP call: the open-order list is served from the cache, with the ERP's own time.
    assert orders.list_calls == 1
    assert every["retrieved_at"] == "2026-12-11T12:00:00Z"
    assert (await api.get("/api/v1/orders", params={"filter": "late"}, headers=h)).status_code == 422


async def test_unknown_order_is_404_and_bad_number_is_422(
    ctx: tuple[httpx.AsyncClient, FakeOrders], make_token: TokenFactory
) -> None:
    api, _ = ctx
    h = human(make_token, "orders:read")
    resp = await api.get("/api/v1/orders/PO-99999", headers=h)
    assert resp.status_code == 404 and resp.json()["title"] == "ORDER_NOT_FOUND"
    assert (await api.get("/api/v1/orders/DROP TABLE", headers=h)).status_code == 422


async def test_audit_filters_are_closed(
    ctx: tuple[httpx.AsyncClient, FakeOrders], make_token: TokenFactory
) -> None:
    api, _ = ctx
    h = human(make_token, "audit:read")
    assert (
        await api.get("/api/v1/audit/tool-invocations", params={"outcome": "forbidden"}, headers=h)
    ).status_code == 200
    for bad in ({"outcome": "anything"}, {"tool": "x; drop"}, {"correlation_id": "short"}, {"limit": 501}):
        assert (await api.get("/api/v1/audit/tool-invocations", params=bad, headers=h)).status_code == 422
    usage = (await api.get("/api/v1/llm-usage", params={"days": 7}, headers=h)).json()
    assert usage["window_days"] == 7 and "totals" in usage
    assert (await api.get("/api/v1/llm-usage", params={"days": 365}, headers=h)).status_code == 422


async def test_agent_history_is_only_the_callers_own(
    ctx: tuple[httpx.AsyncClient, FakeOrders], make_token: TokenFactory
) -> None:
    api, _ = ctx
    runs = (await api.get("/api/v1/agent/history", headers=human(make_token, "agent:run"))).json()
    assert runs == []  # a fresh subject has no runs, whatever other users asked


async def test_cors_allows_only_the_dashboard_origin(ctx: tuple[httpx.AsyncClient, FakeOrders]) -> None:
    api, _ = ctx
    preflight = {"Access-Control-Request-Method": "GET", "Access-Control-Request-Headers": "authorization"}
    ok = await api.options("/api/v1/me", headers={"Origin": ORIGIN, **preflight})
    assert ok.headers.get("access-control-allow-origin") == ORIGIN
    assert "access-control-allow-credentials" not in ok.headers
    evil = await api.options("/api/v1/me", headers={"Origin": "http://evil.test", **preflight})
    assert "access-control-allow-origin" not in evil.headers


# ------------------------------------------------------------------------------- review R5 regressions


@pytest.mark.parametrize(
    "path", ["/api/v1/overview", "/api/v1/alerts", "/api/v1/integrations", "/api/v1/jobs"]
)
async def test_shared_panels_need_a_business_scope(
    ctx: tuple[httpx.AsyncClient, FakeOrders], make_token: TokenFactory, path: str
) -> None:
    api, _ = ctx
    resp = await api.get(path, headers=human(make_token, "openid profile"))
    assert resp.status_code == 403


async def test_job_summaries_are_hidden_without_their_scope(
    ctx: tuple[httpx.AsyncClient, FakeOrders],
    make_token: TokenFactory,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    api, _ = ctx
    async with session_factory.begin() as s:
        s.add(
            JobExecution(
                job_name="monitor_orders",
                status="SUCCEEDED",
                started_at=datetime.now(UTC),
                finished_at=datetime.now(UTC),
                duration_ms=5,
                summary={"open_orders": 39},
            )
        )
    auditor = (await api.get("/api/v1/jobs", headers=human(make_token, "audit:read"))).json()
    manager = (await api.get("/api/v1/jobs", headers=human(make_token, ALL))).json()
    assert all(j["summary"] == {} for j in auditor if j["job_name"] == "monitor_orders")
    assert any(j["summary"].get("open_orders") == 39 for j in manager if j["job_name"] == "monitor_orders")


class SlowOrders(FakeOrders):
    async def list_open_orders(self) -> OpenOrdersResult:
        await asyncio.sleep(5)
        return await super().list_open_orders()


async def test_slow_erp_is_a_bounded_503(
    database_url: str,
    session_factory: async_sessionmaker[AsyncSession],
    jwks: dict[str, Any],
    make_token: TokenFactory,
) -> None:
    jwks_http = httpx.AsyncClient(transport=httpx.MockTransport(JwksServer(jwks).handler))
    settings = make_settings(
        database_url, erp_timeout_seconds=0.1, erp_max_retries=0, orders_tool_timeout_seconds=0.5
    )
    app = create_api_app(
        settings,
        session_factory=session_factory,
        validator=make_validator(API_AUD, jwks_http),
        dashboard=DashboardDeps(
            queries=DashboardQueries(session_factory), cache=ReadThroughCache(None), orders=SlowOrders()
        ),  # type: ignore[arg-type]
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api.test") as api:
        resp = await api.get("/api/v1/orders", headers=human(make_token, "orders:read"))
    await jwks_http.aclose()
    assert resp.status_code == 503 and resp.json()["title"] == "UPSTREAM_TIMEOUT"
