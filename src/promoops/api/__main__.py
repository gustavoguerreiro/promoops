"""Entrypoint: ``python -m promoops.api`` (or ``promoops-api``)."""

import asyncio
import contextlib
import logging
import os

import httpx
import redis.asyncio as aioredis
import uvicorn
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops import telemetry
from promoops.agent.__main__ import build_provider
from promoops.agent.config import AgentSettings
from promoops.agent.delegation import DelegatedAgentRunner, SqlRunReader
from promoops.api.app import DashboardDeps, create_api_app
from promoops.cache import ReadThroughCache
from promoops.config import get_settings
from promoops.dashboard.queries import DashboardQueries
from promoops.db.session import create_engine, create_session_factory
from promoops.log import configure_logging
from promoops.logistics.calendar import BusinessCalendar
from promoops.logistics.service import LogisticsService
from promoops.monitoring.wiring import carrier_client, erp_client
from promoops.orders.service import OrdersService
from promoops.purchasing.service import PurchasingService
from promoops.security.jwt import JwksCache, JwtValidator


async def serve() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    telemetry.setup_from_settings("api", settings)
    engine = create_engine(
        settings.database_url.get_secret_value(),
        statement_timeout_ms=settings.db_statement_timeout_ms,
        pool_size=settings.db_pool_size,
    )
    telemetry.instrument_engine(engine)
    async with httpx.AsyncClient(trust_env=False) as jwks_http:
        validator = JwtValidator(
            issuer=settings.oidc_issuer,
            audience=settings.api_audience,
            jwks=JwksCache(
                settings.oidc_jwks_url,
                jwks_http,
                ttl_seconds=settings.jwks_cache_ttl_seconds,
                min_refresh_interval_seconds=settings.jwks_min_refresh_interval_seconds,
            ),
            leeway_seconds=settings.jwt_leeway_seconds,
        )
        sessions = create_session_factory(engine)
        runner, reader = await _agent(sessions)
        purchasing = PurchasingService(
            sessions,
            calendar=BusinessCalendar.with_holidays(settings.business_holidays),
            business_time_zone=settings.business_time_zone,
        )
        # Short timeouts: an unreachable Redis must degrade to a direct read, not hang it (review R5-05).
        redis_client = aioredis.from_url(  # type: ignore[no-untyped-call]
            settings.redis_url, socket_connect_timeout=0.3, socket_timeout=0.3
        )
        erp = erp_client(settings) if settings.erp_password.get_secret_value() else None
        carrier = carrier_client(settings) if settings.carrier_api_key.get_secret_value() else None
        dashboard = DashboardDeps(
            queries=DashboardQueries(sessions),
            cache=ReadThroughCache(redis_client),
            orders=OrdersService(erp, business_time_zone=settings.business_time_zone) if erp else None,
            logistics=LogisticsService(
                sessions,
                carrier,
                calendar=BusinessCalendar.with_holidays(settings.business_holidays),
                business_time_zone=settings.business_time_zone,
            )
            if carrier
            else None,
        )
        app = create_api_app(
            settings,
            session_factory=sessions,
            validator=validator,
            agent_runner=runner,
            agent_reader=reader,
            purchasing=purchasing,
            dashboard=dashboard,
        )
        config = uvicorn.Config(
            app,
            host=os.environ.get("PROMOOPS_BIND_HOST", "127.0.0.1"),
            port=int(os.environ.get("PROMOOPS_PORT", "8000")),
            log_config=None,
            proxy_headers=False,
            timeout_graceful_shutdown=10,
        )
        try:
            refresher = asyncio.create_task(telemetry.refresh_forever(dashboard.queries.count_pending))
            try:
                await uvicorn.Server(config).serve()
            finally:
                refresher.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await refresher  # stopped before the engine it queries is disposed (review R6a-08)
        finally:
            await engine.dispose()


async def _agent(
    sessions: async_sessionmaker[AsyncSession],
) -> tuple[DelegatedAgentRunner | None, SqlRunReader | None]:
    """Delegated agent runs (spec 4a) are enabled when the agent client secret is configured."""
    agent_settings = AgentSettings()
    if not agent_settings.client_secret.get_secret_value():
        logging.getLogger(__name__).warning(
            "agent_routes_disabled", extra={"reason": "no AGENT_CLIENT_SECRET"}
        )
        return None, None
    provider = await build_provider(agent_settings, None)  # anthropic mode fails fast here (ADR-0006)
    return DelegatedAgentRunner(agent_settings, sessions, provider), SqlRunReader(sessions)


def main() -> None:
    asyncio.run(serve())


if __name__ == "__main__":
    main()
