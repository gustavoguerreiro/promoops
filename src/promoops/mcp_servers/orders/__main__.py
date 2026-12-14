"""Entrypoint: ``python -m promoops.mcp_servers.orders``."""

import asyncio
import os
import sys
from pathlib import Path

import httpx
import uvicorn

from promoops import telemetry
from promoops.config import get_settings
from promoops.db.session import create_engine, create_session_factory
from promoops.integrations.legacy_erp import LegacyErpClient
from promoops.integrations.resilience import RetryPolicy
from promoops.log import configure_logging
from promoops.logistics.calendar import BusinessCalendar
from promoops.mcp_servers.orders.server import create_orders_mcp_app
from promoops.orders.service import OrdersService
from promoops.purchasing.execution import ExecutionService
from promoops.purchasing.service import PurchasingService
from promoops.security.jwt import JwksCache, JwtValidator
from promoops.security.mcp_auth import McpJwtTokenVerifier


async def serve() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    telemetry.setup_from_settings("orders-mcp", settings)
    if not settings.erp_password.get_secret_value():
        # Fail fast and explicitly: never start in a degraded "mock" mode (CLAUDE.md, no silent fallbacks).
        sys.exit("PROMOOPS_ERP_PASSWORD is required for orders-mcp")
    engine = create_engine(
        settings.database_url.get_secret_value(),
        statement_timeout_ms=settings.db_statement_timeout_ms,
        pool_size=settings.db_pool_size,
    )
    telemetry.instrument_engine(engine)
    erp = LegacyErpClient(
        wsdl_path=Path(settings.erp_wsdl_path),
        endpoint_url=settings.erp_endpoint_url,
        username=settings.erp_username,
        password=settings.erp_password,
        timeout_seconds=settings.erp_timeout_seconds,
        retry=RetryPolicy(max_retries=settings.erp_max_retries),
        erp_time_zone=settings.erp_time_zone,
    )
    async with httpx.AsyncClient(trust_env=False) as jwks_http:
        validator = JwtValidator(
            issuer=settings.oidc_issuer,
            audience=settings.orders_mcp_resource,
            jwks=JwksCache(
                settings.oidc_jwks_url,
                jwks_http,
                ttl_seconds=settings.jwks_cache_ttl_seconds,
                min_refresh_interval_seconds=settings.jwks_min_refresh_interval_seconds,
            ),
            leeway_seconds=settings.jwt_leeway_seconds,
            exclusive_audience=True,
        )
        sessions = create_session_factory(engine)
        app = create_orders_mcp_app(
            settings,
            service=OrdersService(erp, business_time_zone=settings.business_time_zone),
            session_factory=sessions,
            token_verifier=McpJwtTokenVerifier(validator),
            purchasing=PurchasingService(
                sessions,
                calendar=BusinessCalendar.with_holidays(settings.business_holidays),
                business_time_zone=settings.business_time_zone,
            ),
            execution=ExecutionService(sessions, erp),
        )
        config = uvicorn.Config(
            app,
            host=os.environ.get("PROMOOPS_BIND_HOST", "127.0.0.1"),
            port=int(os.environ.get("PROMOOPS_PORT", "8102")),
            log_config=None,
            proxy_headers=False,
            timeout_graceful_shutdown=10,
        )
        try:
            await uvicorn.Server(config).serve()
        finally:
            await erp.aclose()
            await engine.dispose()


def main() -> None:
    asyncio.run(serve())


if __name__ == "__main__":
    main()
