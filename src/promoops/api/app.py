"""FastAPI application for non-agent consumers (dashboard, other services).

It reuses the same InventoryService as the MCP server: there is one implementation of the business rules.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated

from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.exceptions import HTTPException as StarletteHTTPException

from promoops import telemetry
from promoops.api.agent_routes import AgentRunner, AgentRunReader, register_agent_routes
from promoops.api.approval_routes import register_approval_routes
from promoops.api.dashboard_routes import register_dashboard_routes
from promoops.cache import ReadThroughCache
from promoops.config import Settings
from promoops.dashboard.queries import DashboardQueries
from promoops.http_middleware import BodyLimitMiddleware, CorrelationIdMiddleware
from promoops.inventory.schemas import StockAvailabilityQuery, StockAvailabilityResult
from promoops.inventory.service import (
    InventoryError,
    InventoryService,
    SkuDiscontinuedError,
)
from promoops.log import correlation_id_var
from promoops.logistics.service import LogisticsService
from promoops.orders.service import OrdersService
from promoops.purchasing.service import PurchasingService
from promoops.security.jwt import JwtValidator, Principal, TokenValidationError
from promoops.security.scopes import INVENTORY_READ, InsufficientScopeError, require_scopes

logger = logging.getLogger(__name__)
# The largest legitimate body is an agent question (2,000 characters) or a draft request; 64 KiB leaves
# ample headroom while keeping an unauthenticated client from making the API parse megabytes (R7S-03).
API_MAX_BODY_BYTES = 64 * 1024

_bearer = HTTPBearer(auto_error=False)


class ProblemError(Exception):
    def __init__(self, status: int, code: str, detail: str, headers: dict[str, str] | None = None) -> None:
        super().__init__(detail)
        self.status, self.code, self.detail, self.headers = status, code, detail, headers


def _problem(status: int, code: str, detail: str, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(
        {
            "type": f"urn:promoops:error:{code.lower()}",
            "title": code,
            "status": status,
            "detail": detail,
            "correlation_id": correlation_id_var.get(),
        },
        status_code=status,
        media_type="application/problem+json",
        headers=headers,
    )


def _insufficient_scope_challenge(missing: frozenset[str]) -> str:
    return f'Bearer error="insufficient_scope", scope="{" ".join(sorted(missing))}"'


@dataclass(frozen=True)
class DashboardDeps:
    """What the dashboard routes need beyond the inventory service (spec 5)."""

    queries: DashboardQueries
    cache: ReadThroughCache
    orders: OrdersService | None = None
    logistics: LogisticsService | None = None


def create_api_app(
    settings: Settings,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    validator: JwtValidator,
    agent_runner: AgentRunner | None = None,
    agent_reader: AgentRunReader | None = None,
    purchasing: PurchasingService | None = None,
    dashboard: DashboardDeps | None = None,
) -> FastAPI:
    app = FastAPI(
        title="PromoOps API",
        version="0.1.0",
        description="Synthetic data only. Independent portfolio project; not affiliated with any supplier.",
    )
    service = InventoryService(
        session_factory, stale_after=timedelta(hours=settings.inventory_stale_after_hours)
    )

    async def principal(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> Principal:
        challenge = {"WWW-Authenticate": 'Bearer realm="promoops-api"'}
        if credentials is None:
            raise ProblemError(401, "UNAUTHENTICATED", "Bearer token required.", challenge)
        try:
            return await validator.validate(credentials.credentials)
        except TokenValidationError as exc:
            logger.info("api_token_rejected", extra={"reason": exc.reason})
            raise ProblemError(401, "UNAUTHENTICATED", "Invalid or expired token.", challenge) from None

    def scoped(*scopes: str) -> Callable[[Principal], Awaitable[Principal]]:
        async def dependency(p: Annotated[Principal, Depends(principal)]) -> Principal:
            try:
                require_scopes(p.scopes, *scopes)
            except InsufficientScopeError as exc:
                headers = {"WWW-Authenticate": _insufficient_scope_challenge(exc.missing)}
                raise ProblemError(403, "FORBIDDEN", "Insufficient scope.", headers) from None
            return p

        return dependency

    @app.exception_handler(ProblemError)
    async def _problem_handler(_: Request, exc: ProblemError) -> JSONResponse:
        if exc.status in (401, 403):
            # The stable code tells an operator why; the metric only counts by status (runbook:
            # elevated authorization failures).
            logger.info("api_request_refused", extra={"status": exc.status, "error_code": exc.code})
        return _problem(exc.status, exc.code, exc.detail, exc.headers)

    @app.exception_handler(RequestValidationError)
    async def _validation_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        fields = sorted({".".join(str(p) for p in e.get("loc", ())[1:]) for e in exc.errors()})
        return _problem(422, "INVALID_ARGUMENT", f"Invalid parameter(s): {', '.join(fields)}.")

    # Registered on Starlette's base class so routing errors (404/405) are problem+json too (review F-09).
    @app.exception_handler(StarletteHTTPException)
    async def _http_handler(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return _problem(exc.status_code, "HTTP_ERROR", str(exc.detail))

    @app.get("/health/live", tags=["health"])
    async def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready", tags=["health"])
    async def ready() -> JSONResponse:
        try:
            async with asyncio.timeout(1.0), session_factory() as session:
                await session.execute(text("SELECT 1"))
        except Exception:  # readiness must report, not raise
            logger.warning("readiness_check_failed", exc_info=True)
            return JSONResponse({"status": "not_ready", "checks": {"database": "error"}}, status_code=503)
        return JSONResponse({"status": "ready", "checks": {"database": "ok"}})

    @app.get(
        "/api/v1/inventory/availability",
        response_model=StockAvailabilityResult,
        tags=["inventory"],
        summary="Check stock availability for a SKU and quantity",
    )
    async def availability(
        query: Annotated[StockAvailabilityQuery, Query()],
        _: Annotated[Principal, Depends(scoped(INVENTORY_READ))],
    ) -> StockAvailabilityResult:
        try:
            async with asyncio.timeout(settings.tool_timeout_seconds):
                return await service.check_availability(query)
        except TimeoutError:
            raise ProblemError(504, "TIMEOUT", "The inventory lookup timed out; retry later.") from None
        except SkuDiscontinuedError as exc:
            raise ProblemError(409, exc.code, exc.message) from None
        except InventoryError as exc:
            raise ProblemError(404, exc.code, exc.message) from None

    if agent_runner is not None and agent_reader is not None:
        register_agent_routes(
            app, scoped=scoped, problem=ProblemError, runner=agent_runner, reader=agent_reader
        )

    if purchasing is not None:
        register_approval_routes(
            app,
            scoped=scoped,
            problem=ProblemError,
            purchasing=purchasing,
            executions=dashboard.queries.executions_for if dashboard else None,
        )
    if dashboard is not None:
        register_dashboard_routes(
            app,
            principal=principal,
            problem=ProblemError,
            queries=dashboard.queries,
            inventory=service,
            orders=dashboard.orders,
            upstream_timeout_seconds=settings.orders_tool_timeout_seconds,
            logistics=dashboard.logistics,
            cache=dashboard.cache,
        )
        # Exactly the dashboard origin(s); credentials are bearer tokens, never cookies.
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.dashboard_origins,
            allow_methods=["GET", "POST"],
            allow_headers=["Authorization", "Content-Type", "X-Correlation-ID"],
            allow_credentials=False,
            expose_headers=["X-Correlation-ID"],
            max_age=600,
        )

    # Outermost after the correlation ID: oversized bodies are refused before routing and authentication.
    app.add_middleware(BodyLimitMiddleware, max_bytes=API_MAX_BODY_BYTES)
    app.add_middleware(CorrelationIdMiddleware)
    telemetry.instrument_app(app)
    return app
