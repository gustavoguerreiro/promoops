"""Entrypoint: ``python -m promoops.mcp_servers.logistics``."""

import asyncio
import os
import sys

import httpx
import uvicorn

from promoops import telemetry
from promoops.config import get_settings
from promoops.db.session import create_engine, create_session_factory
from promoops.integrations.carrier import CarrierClient
from promoops.integrations.resilience import RetryPolicy
from promoops.log import configure_logging
from promoops.logistics.calendar import BusinessCalendar
from promoops.logistics.service import LogisticsService
from promoops.mcp_servers.logistics.server import create_logistics_mcp_app
from promoops.security.jwt import JwksCache, JwtValidator
from promoops.security.mcp_auth import McpJwtTokenVerifier


async def serve() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    telemetry.setup_from_settings("logistics-mcp", settings)
    if not settings.carrier_api_key.get_secret_value():
        sys.exit("PROMOOPS_CARRIER_API_KEY is required for logistics-mcp")  # no silent mock mode
    engine = create_engine(
        settings.database_url.get_secret_value(),
        statement_timeout_ms=settings.db_statement_timeout_ms,
        pool_size=settings.db_pool_size,
    )
    telemetry.instrument_engine(engine)
    carrier = CarrierClient(
        base_url=settings.carrier_base_url,
        api_key=settings.carrier_api_key,
        timeout_seconds=settings.carrier_timeout_seconds,
        retry=RetryPolicy(max_retries=settings.carrier_max_retries),
        max_retry_after_seconds=settings.carrier_max_retry_after_seconds,
    )
    session_factory = create_session_factory(engine)
    async with httpx.AsyncClient(trust_env=False) as jwks_http:
        validator = JwtValidator(
            issuer=settings.oidc_issuer,
            audience=settings.logistics_mcp_resource,
            jwks=JwksCache(
                settings.oidc_jwks_url,
                jwks_http,
                ttl_seconds=settings.jwks_cache_ttl_seconds,
                min_refresh_interval_seconds=settings.jwks_min_refresh_interval_seconds,
            ),
            leeway_seconds=settings.jwt_leeway_seconds,
            exclusive_audience=True,
        )
        service = LogisticsService(
            session_factory,
            carrier,
            calendar=BusinessCalendar.with_holidays(settings.business_holidays),
            business_time_zone=settings.business_time_zone,
        )
        app = create_logistics_mcp_app(
            settings,
            service=service,
            session_factory=session_factory,
            token_verifier=McpJwtTokenVerifier(validator),
        )
        config = uvicorn.Config(
            app,
            host=os.environ.get("PROMOOPS_BIND_HOST", "127.0.0.1"),
            port=int(os.environ.get("PROMOOPS_PORT", "8103")),
            log_config=None,
            proxy_headers=False,
            timeout_graceful_shutdown=10,
        )
        try:
            await uvicorn.Server(config).serve()
        finally:
            await carrier.aclose()
            await engine.dispose()


def main() -> None:
    asyncio.run(serve())


if __name__ == "__main__":
    main()
