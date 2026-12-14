"""Entrypoint: ``python -m promoops.mcp_servers.inventory`` (or ``promoops-inventory-mcp``)."""

import asyncio
import os

import httpx
import uvicorn

from promoops import telemetry
from promoops.config import get_settings
from promoops.db.session import create_engine, create_session_factory
from promoops.log import configure_logging
from promoops.mcp_servers.inventory.server import create_inventory_mcp_app
from promoops.security.jwt import JwksCache, JwtValidator
from promoops.security.mcp_auth import McpJwtTokenVerifier


async def serve() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    telemetry.setup_from_settings("inventory-mcp", settings)
    engine = create_engine(
        settings.database_url.get_secret_value(),
        statement_timeout_ms=settings.db_statement_timeout_ms,
        pool_size=settings.db_pool_size,
    )
    telemetry.instrument_engine(engine)
    async with httpx.AsyncClient(trust_env=False) as jwks_http:
        validator = JwtValidator(
            issuer=settings.oidc_issuer,
            audience=settings.inventory_mcp_resource,
            jwks=JwksCache(
                settings.oidc_jwks_url,
                jwks_http,
                ttl_seconds=settings.jwks_cache_ttl_seconds,
                min_refresh_interval_seconds=settings.jwks_min_refresh_interval_seconds,
            ),
            leeway_seconds=settings.jwt_leeway_seconds,
            exclusive_audience=True,
        )
        app = create_inventory_mcp_app(
            settings,
            session_factory=create_session_factory(engine),
            token_verifier=McpJwtTokenVerifier(validator),
        )
        config = uvicorn.Config(
            app,
            host=os.environ.get("PROMOOPS_BIND_HOST", "127.0.0.1"),
            port=int(os.environ.get("PROMOOPS_PORT", "8101")),
            log_config=None,  # keep our JSON logging
            proxy_headers=False,
            timeout_graceful_shutdown=10,
        )
        try:
            await uvicorn.Server(config).serve()
        finally:
            await engine.dispose()


def main() -> None:
    asyncio.run(serve())


if __name__ == "__main__":
    main()
