"""Read API for the operations dashboard (spec 5, FR-5-5, FR-5-7).

Every route requires a *human* token (a login client), and each page's data requires that page's scope.
The UI hides what the token cannot reach, but these checks are the control.
"""

import asyncio
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Path, Query
from pydantic import BaseModel

from promoops.api.agent_routes import HUMAN_CLIENTS, owner_of
from promoops.cache import ReadThroughCache
from promoops.dashboard.queries import (
    AlertView,
    DashboardQueries,
    DecisionView,
    IntegrationStatusView,
    JobView,
    RunSummaryView,
    ToolInvocationView,
    UsageView,
    visible_alert_kinds,
)
from promoops.errors import DomainError
from promoops.inventory.schemas import InventoryLevelsResult
from promoops.inventory.service import InventoryService
from promoops.logistics.schemas import ShipmentView, TrackingNumber
from promoops.logistics.service import LogisticsService
from promoops.orders.domain import OrderNotFoundError
from promoops.orders.schemas import (
    OpenOrdersResult,
    OpenOrderView,
    OrderStatusResult,
    PurchaseOrderNumber,
    PurchaseOrderResult,
)
from promoops.orders.service import OrdersService
from promoops.security.jwt import Principal
from promoops.security.scopes import (
    AGENT_RUN,
    AUDIT_READ,
    INVENTORY_READ,
    LOGISTICS_READ,
    ORDERS_APPROVE,
    ORDERS_READ,
)

ORDERS_LIST_TTL = 30
ORDER_DETAIL_TTL = 60
PAGE_SCOPES = {
    "inventory": INVENTORY_READ,
    "orders": ORDERS_READ,
    "shipments": LOGISTICS_READ,
    "assistant": AGENT_RUN,
    "approvals": ORDERS_APPROVE,
    "audit": AUDIT_READ,
    "llm_usage": AUDIT_READ,
}
# Any of these opens the shared panels; each job's run summary is shown only with its data's scope.
READ_SCOPES = frozenset({INVENTORY_READ, ORDERS_READ, LOGISTICS_READ, AGENT_RUN, ORDERS_APPROVE, AUDIT_READ})
JOB_SCOPES = {
    "monitor_inventory": INVENTORY_READ,
    "monitor_orders": ORDERS_READ,
    "monitor_shipments": LOGISTICS_READ,
    "reconcile_executions": ORDERS_APPROVE,
}


OVERVIEW_JOBS = [
    "monitor_inventory",
    "monitor_orders",
    "monitor_shipments",
    "check_integrations",
    "reconcile_executions",
]


class UpstreamTimeoutError(DomainError):
    code = "UPSTREAM_TIMEOUT"
    audit_outcome = "upstream_error"


def visible_job(job: JobView, scopes: frozenset[str]) -> JobView:
    """Run summaries carry business counts (open orders, low stock): hide them without the scope (R5-10)."""
    scope = JOB_SCOPES.get(job.job_name)
    return job if scope is None or scope in scopes else job.model_copy(update={"summary": {}})


_SEARCH = re.compile(r"^[A-Za-z0-9 -]{1,40}$")


class MeView(BaseModel):
    subject: str
    username: str | None
    scopes: list[str]
    pages: dict[str, bool]
    synthetic_data: bool = True


class OverviewView(BaseModel):
    generated_at: datetime
    orders: dict[str, Any] | None
    inventory: dict[str, Any] | None
    approvals: dict[str, Any] | None
    integrations: list[dict[str, Any]]
    recent_alerts: list[AlertView]
    jobs: list[JobView]


class OrderDetailView(BaseModel):
    status: OrderStatusResult
    purchase_order: PurchaseOrderResult | None
    promoops_executions: list[dict[str, Any]]


def register_dashboard_routes(
    app: FastAPI,
    *,
    principal: Callable[..., Awaitable[Principal]],
    problem: Callable[..., Exception],
    queries: DashboardQueries,
    inventory: InventoryService,
    orders: OrdersService | None,
    logistics: LogisticsService | None,
    cache: ReadThroughCache,
    upstream_timeout_seconds: float = 15.0,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> None:
    async def human(p: Annotated[Principal, Depends(principal)]) -> Principal:
        if p.client_id not in HUMAN_CLIENTS:
            raise problem(
                403, "HUMAN_TOKEN_REQUIRED", "The dashboard API serves people, not machine clients."
            )
        return p

    async def reader(p: Annotated[Principal, Depends(human)]) -> Principal:
        """Shared panels (overview, alerts, integrations, jobs) need at least one business scope."""
        if not p.scopes & READ_SCOPES:
            raise problem(403, "FORBIDDEN", "Your role does not include any operations data.")
        return p

    async def deadline[T](load: Awaitable[T]) -> T:
        # An upstream read is bounded like the MCP tools' reads, so a slow ERP cannot hold requests open
        # (review R5-07). The timeout is a DomainError, so callers map it like any upstream failure.
        try:
            async with asyncio.timeout(upstream_timeout_seconds):
                return await load
        except TimeoutError:
            raise UpstreamTimeoutError("The upstream system did not answer in time.") from None

    def needs(scope: str) -> Callable[..., Awaitable[Principal]]:
        async def dependency(p: Annotated[Principal, Depends(human)]) -> Principal:
            if scope not in p.scopes:
                raise problem(
                    403,
                    "FORBIDDEN",
                    "Your role does not allow this page.",
                    {"WWW-Authenticate": f'Bearer error="insufficient_scope", scope="{scope}"'},
                )
            return p

        return dependency

    def upstream(exc: DomainError) -> Exception:
        status = (
            404
            if isinstance(exc, OrderNotFoundError)
            else (503 if exc.audit_outcome == "upstream_error" else 422)
        )
        return problem(status, exc.code, exc.message)

    async def open_orders() -> OpenOrdersResult:
        if orders is None:
            raise problem(503, "ORDERS_UNAVAILABLE", "Order tracking is not configured.")
        return await cache.get_or_load(
            "orders:open", ORDERS_LIST_TTL, OpenOrdersResult, lambda: deadline(orders.list_open_orders())
        )

    @app.get("/api/v1/me", response_model=MeView, tags=["dashboard"])
    async def me(p: Annotated[Principal, Depends(human)]) -> MeView:
        username = p.claims.get("preferred_username")
        return MeView(
            subject=p.subject,
            username=username if isinstance(username, str) else None,
            scopes=sorted(p.scopes),
            pages={k: v in p.scopes for k, v in PAGE_SCOPES.items()},
        )

    @app.get("/api/v1/me/customers", tags=["dashboard"])
    async def my_customers(p: Annotated[Principal, Depends(needs(AGENT_RUN))]) -> list[dict[str, str]]:
        return await queries.customers(p.subject)

    @app.get("/api/v1/overview", response_model=OverviewView, tags=["dashboard"])
    async def overview(p: Annotated[Principal, Depends(reader)]) -> OverviewView:
        kinds = visible_alert_kinds(p.scopes)
        # Batched reads: one round trip per kind instead of one per job and per integration (spec 7a).
        # They run one after another on purpose: gathering them would hold up to five pooled connections
        # per request, and a few concurrent overviews could starve approvals of connections (review R7A-05).
        counts = await queries.alert_counts(kinds)
        succeeded = await queries.latest_jobs(["monitor_orders", "monitor_inventory"], succeeded_only=True)
        latest = await queries.latest_jobs(OVERVIEW_JOBS, succeeded_only=False)
        checks = await queries.integrations(history=1)
        pending = await queries.pending_approvals(clock()) if ORDERS_APPROVE in p.scopes else None
        orders_part = inventory_part = approvals_part = None
        if ORDERS_READ in p.scopes:
            job = succeeded.get("monitor_orders")
            orders_part = {
                "open_orders": job.summary.get("open_orders") if job else None,
                "delayed": counts.get("ORDER_DELAYED", 0),
                "at_risk": counts.get("ORDER_AT_RISK", 0),
                "as_of": job.finished_at if job else None,
            }
        if INVENTORY_READ in p.scopes:
            job = succeeded.get("monitor_inventory")
            inventory_part = {
                "low_stock": counts.get("LOW_STOCK", 0),
                "stale": counts.get("STALE_INVENTORY", 0),
                "as_of": job.finished_at if job else None,
            }
        if pending is not None:
            approvals_part = {"pending": pending}
        integrations = [
            {"integration": i.integration, "status": i.status, "checked_at": i.checked_at} for i in checks
        ]
        latest_jobs = [visible_job(latest[name], p.scopes) for name in OVERVIEW_JOBS if name in latest]
        return OverviewView(
            generated_at=clock(),
            orders=orders_part,
            inventory=inventory_part,
            approvals=approvals_part,
            integrations=integrations,
            recent_alerts=await queries.alerts(kinds, limit=10),
            jobs=latest_jobs,
        )

    @app.get("/api/v1/alerts", response_model=list[AlertView], tags=["dashboard"])
    async def alerts(
        p: Annotated[Principal, Depends(reader)],
        status: Annotated[Literal["OPEN", "RESOLVED"] | None, Query()] = "OPEN",
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
    ) -> list[AlertView]:
        return await queries.alerts(visible_alert_kinds(p.scopes), status=status, limit=limit)

    @app.get("/api/v1/inventory/levels", response_model=InventoryLevelsResult, tags=["dashboard"])
    async def inventory_levels(
        _: Annotated[Principal, Depends(needs(INVENTORY_READ))],
        search: Annotated[str | None, Query(pattern=_SEARCH.pattern)] = None,
        warehouse: Annotated[str | None, Query(pattern=r"^[A-Z]{3}-[0-9]{2}$")] = None,
        low_stock_only: bool = False,
    ) -> InventoryLevelsResult:
        return await inventory.list_levels(
            search=search, warehouse_code=warehouse, low_stock_only=low_stock_only
        )

    @app.get("/api/v1/orders", response_model=OpenOrdersResult, tags=["dashboard"])
    async def list_orders(
        _: Annotated[Principal, Depends(needs(ORDERS_READ))],
        search: Annotated[str | None, Query(pattern=r"^[A-Za-z0-9-]{1,20}$")] = None,
        filter: Annotated[Literal["all", "delayed", "at_risk"], Query()] = "all",
    ) -> OpenOrdersResult:
        try:
            result = await open_orders()
        except DomainError as exc:
            raise upstream(exc) from None
        rows: list[OpenOrderView] = result.orders
        if search:
            needle = search.upper()
            rows = [o for o in rows if needle in o.purchase_order_number or needle in o.factory_order_number]
        if filter == "delayed":
            rows = [o for o in rows if o.is_delayed]
        elif filter == "at_risk":
            rows = [o for o in rows if o.at_risk]
        return result.model_copy(update={"orders": rows})

    @app.get("/api/v1/orders/{purchase_order_number}", response_model=OrderDetailView, tags=["dashboard"])
    async def order_detail(
        _: Annotated[Principal, Depends(needs(ORDERS_READ))],
        purchase_order_number: Annotated[PurchaseOrderNumber, Path()],
    ) -> OrderDetailView:
        if orders is None:
            raise problem(503, "ORDERS_UNAVAILABLE", "Order tracking is not configured.")
        try:
            status = await cache.get_or_load(
                f"order-status:{purchase_order_number}",
                ORDER_DETAIL_TTL,
                OrderStatusResult,
                lambda: deadline(orders.get_order_status(purchase_order_number)),
            )
        except DomainError as exc:
            raise upstream(exc) from None
        try:
            po: PurchaseOrderResult | None = await cache.get_or_load(
                f"purchase-order:{purchase_order_number}",
                ORDER_DETAIL_TTL,
                PurchaseOrderResult,
                lambda: deadline(orders.get_purchase_order(purchase_order_number)),
            )
        except DomainError:
            po = None  # partial data: status is shown, the PO lines are reported unavailable
        executions = [
            {
                "client_reference": e.client_reference,
                "status": e.status,
                "submitted_at": e.submitted_at,
                "amount": str(e.amount),
                "currency": e.currency,
                "approval_id": str(e.approval_id),
            }
            for e in await queries.executions_for_po(purchase_order_number)
        ]
        return OrderDetailView(status=status, purchase_order=po, promoops_executions=executions)

    @app.get("/api/v1/shipments/{tracking_number}", response_model=ShipmentView, tags=["dashboard"])
    async def shipment(
        _: Annotated[Principal, Depends(needs(LOGISTICS_READ))],
        tracking_number: Annotated[TrackingNumber, Path()],
    ) -> ShipmentView:
        if logistics is None:
            raise problem(503, "LOGISTICS_UNAVAILABLE", "Shipment tracking is not configured.")
        try:
            return await deadline(logistics.track_shipment(tracking_number))
        except DomainError as exc:
            raise upstream(exc) from None

    @app.get("/api/v1/agent/history", response_model=list[RunSummaryView], tags=["dashboard"])
    async def agent_history(p: Annotated[Principal, Depends(needs(AGENT_RUN))]) -> list[RunSummaryView]:
        return await queries.own_runs(owner_of(p))

    @app.get("/api/v1/integrations", response_model=list[IntegrationStatusView], tags=["dashboard"])
    async def integrations(_: Annotated[Principal, Depends(reader)]) -> list[IntegrationStatusView]:
        return await queries.integrations()

    @app.get("/api/v1/jobs", response_model=list[JobView], tags=["dashboard"])
    async def jobs(p: Annotated[Principal, Depends(reader)]) -> list[JobView]:
        return [visible_job(j, p.scopes) for j in await queries.jobs()]

    @app.get("/api/v1/audit/tool-invocations", response_model=list[ToolInvocationView], tags=["audit"])
    async def audit_tools(
        _: Annotated[Principal, Depends(needs(AUDIT_READ))],
        outcome: Annotated[
            Literal["success", "tool_error", "upstream_error", "forbidden", "internal_error"] | None, Query()
        ] = None,
        tool: Annotated[str | None, Query(pattern=r"^[a-z_]{1,64}$")] = None,
        correlation_id: Annotated[str | None, Query(pattern=r"^[A-Za-z0-9-]{8,64}$")] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 200,
    ) -> list[ToolInvocationView]:
        return await queries.tool_invocations(
            outcome=outcome, tool=tool, correlation_id=correlation_id, limit=limit
        )

    @app.get("/api/v1/audit/decisions", response_model=list[DecisionView], tags=["audit"])
    async def audit_decisions(
        _: Annotated[Principal, Depends(needs(AUDIT_READ))],
        limit: Annotated[int, Query(ge=1, le=500)] = 200,
    ) -> list[DecisionView]:
        return await queries.decisions(limit)

    @app.get("/api/v1/llm-usage", response_model=UsageView, tags=["audit"])
    async def llm_usage(
        _: Annotated[Principal, Depends(needs(AUDIT_READ))],
        days: Annotated[int, Query(ge=1, le=90)] = 14,
    ) -> UsageView:
        return await queries.usage(days=days, now=clock())
