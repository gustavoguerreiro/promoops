"""Entrypoint: ``python -m promoops.mcp_servers.catalog``."""

import asyncio
import os
import sys

import httpx
import uvicorn

from promoops import telemetry
from promoops.catalog.assets import AssetService
from promoops.catalog.service import CatalogService
from promoops.config import get_settings
from promoops.db.session import create_engine, create_session_factory
from promoops.integrations.catalog import CatalogClient
from promoops.integrations.object_storage import ObjectStorage
from promoops.integrations.resilience import RetryPolicy
from promoops.log import configure_logging
from promoops.mcp_servers.catalog.server import create_catalog_mcp_app
from promoops.security.jwt import JwksCache, JwtValidator
from promoops.security.mcp_auth import McpJwtTokenVerifier


async def serve() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    telemetry.setup_from_settings("catalog-mcp", settings)
    if not settings.catalog_api_key.get_secret_value():
        sys.exit("PROMOOPS_CATALOG_API_KEY is required for catalog-mcp")  # no silent mock mode
    if not (settings.storage_access_key and settings.storage_secret_key.get_secret_value()):
        sys.exit("PROMOOPS_STORAGE_ACCESS_KEY / PROMOOPS_STORAGE_SECRET_KEY are required for catalog-mcp")
    engine = create_engine(
        settings.database_url.get_secret_value(),
        statement_timeout_ms=settings.db_statement_timeout_ms,
        pool_size=settings.db_pool_size,
    )
    telemetry.instrument_engine(engine)
    catalog = CatalogClient(
        endpoint_url=settings.catalog_graphql_url,
        api_key=settings.catalog_api_key,
        timeout_seconds=settings.catalog_timeout_seconds,
        retry=RetryPolicy(max_retries=settings.catalog_max_retries),
    )
    session_factory = create_session_factory(engine)
    async with httpx.AsyncClient(trust_env=False) as jwks_http:
        validator = JwtValidator(
            issuer=settings.oidc_issuer,
            audience=settings.catalog_mcp_resource,
            jwks=JwksCache(
                settings.oidc_jwks_url,
                jwks_http,
                ttl_seconds=settings.jwks_cache_ttl_seconds,
                min_refresh_interval_seconds=settings.jwks_min_refresh_interval_seconds,
            ),
            leeway_seconds=settings.jwt_leeway_seconds,
            exclusive_audience=True,
        )
        storage = ObjectStorage(
            internal_endpoint=settings.storage_internal_endpoint,
            public_endpoint=settings.storage_public_endpoint,
            access_key=settings.storage_access_key,
            secret_key=settings.storage_secret_key,
            bucket=settings.storage_bucket,
            region=settings.storage_region,
        )
        app = create_catalog_mcp_app(
            settings,
            service=CatalogService(catalog),
            assets=AssetService(session_factory, storage, link_ttl_seconds=settings.asset_link_ttl_seconds),
            session_factory=session_factory,
            token_verifier=McpJwtTokenVerifier(validator),
        )
        config = uvicorn.Config(
            app,
            host=os.environ.get("PROMOOPS_BIND_HOST", "127.0.0.1"),
            port=int(os.environ.get("PROMOOPS_PORT", "8104")),
            log_config=None,
            proxy_headers=False,
            timeout_graceful_shutdown=10,
        )
        try:
            await uvicorn.Server(config).serve()
        finally:
            await catalog.aclose()
            await engine.dispose()


def main() -> None:
    asyncio.run(serve())


if __name__ == "__main__":
    main()
