"""Runtime configuration, loaded from environment variables prefixed with ``PROMOOPS_``.

Required values have no defaults on purpose: a service started without them fails fast
instead of silently connecting to the wrong database or trusting the wrong issuer.
"""

import re
from datetime import date
from functools import lru_cache
from typing import Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from promoops.logistics.holidays import DEFAULT_BUSINESS_HOLIDAYS


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PROMOOPS_", env_file=".env", extra="ignore")

    # --- Database -------------------------------------------------------------------------
    database_url: SecretStr = Field(description="SQLAlchemy async URL, e.g. postgresql+asyncpg://...")
    db_statement_timeout_ms: int = Field(default=2000, ge=100, le=60_000)
    db_pool_size: int = Field(default=5, ge=1, le=50)

    # --- Identity (OIDC / OAuth resource server) ----------------------------------------------
    oidc_issuer: str = Field(description="Exact expected `iss` claim.")
    # Pinned JWKS location. Never derived from token contents (prevents attacker-chosen key URLs).
    oidc_jwks_url: str
    jwt_leeway_seconds: int = Field(default=30, ge=0, le=120)
    jwks_cache_ttl_seconds: int = Field(default=600, ge=30)
    jwks_min_refresh_interval_seconds: int = Field(default=30, ge=1)

    # --- Inventory MCP server ----------------------------------------------------------------
    inventory_mcp_resource: str = Field(
        default="http://localhost:8101/mcp",
        description="Canonical resource URI of the inventory MCP server; tokens must carry it in `aud`.",
    )
    # Exact values by default: the SDK's ":*" wildcard is a prefix match (security review I-2).
    inventory_mcp_allowed_hosts: list[str] = ["localhost:8101", "127.0.0.1:8101"]
    inventory_mcp_allowed_origins: list[str] = ["http://localhost:8101", "http://127.0.0.1:8101"]
    inventory_stale_after_hours: int = Field(default=24, ge=1, le=24 * 30)
    tool_timeout_seconds: float = Field(default=5.0, gt=0, le=60)

    # --- Orders MCP server + legacy ERP adapter ------------------------------------------------
    orders_mcp_resource: str = "http://localhost:8102/mcp"
    orders_mcp_allowed_hosts: list[str] = ["localhost:8102", "127.0.0.1:8102"]
    orders_mcp_allowed_origins: list[str] = ["http://localhost:8102", "http://127.0.0.1:8102"]
    # Must exceed the adapter's worst case: (1 + retries) x attempt timeout + backoff.
    orders_tool_timeout_seconds: float = Field(default=15.0, gt=0, le=60)
    erp_endpoint_url: str = "http://localhost:8201/erp/OrderService"
    erp_wsdl_path: str = "contracts/legacy-erp/LegacyErpOrderService.wsdl"
    erp_username: str = "promoops-orders"
    erp_password: SecretStr = SecretStr("")
    erp_timeout_seconds: float = Field(default=3.0, gt=0, le=30)
    erp_max_retries: int = Field(default=2, ge=0, le=5)
    business_time_zone: str = "America/New_York"  # calendar used to judge "late"
    erp_time_zone: str = "America/New_York"  # zone of the ERP's zone-less local timestamps

    # --- Logistics MCP server + carrier adapter -------------------------------------------------
    logistics_mcp_resource: str = "http://localhost:8103/mcp"
    logistics_mcp_allowed_hosts: list[str] = ["localhost:8103", "127.0.0.1:8103"]
    logistics_mcp_allowed_origins: list[str] = ["http://localhost:8103", "http://127.0.0.1:8103"]
    logistics_tool_timeout_seconds: float = Field(default=12.0, gt=0, le=60)
    carrier_base_url: str = "http://localhost:8202"
    carrier_api_key: SecretStr = SecretStr("")
    carrier_timeout_seconds: float = Field(default=2.0, gt=0, le=30)
    carrier_max_retries: int = Field(default=2, ge=0, le=5)
    carrier_max_retry_after_seconds: float = Field(default=2.0, ge=0, le=10)
    business_holidays: list[date] = Field(default_factory=lambda: list(DEFAULT_BUSINESS_HOLIDAYS))

    # --- Catalog MCP server + GraphQL adapter -------------------------------------------------
    catalog_mcp_resource: str = "http://localhost:8104/mcp"
    catalog_mcp_allowed_hosts: list[str] = ["localhost:8104", "127.0.0.1:8104"]
    catalog_mcp_allowed_origins: list[str] = ["http://localhost:8104", "http://127.0.0.1:8104"]
    catalog_tool_timeout_seconds: float = Field(default=12.0, gt=0, le=60)
    catalog_graphql_url: str = "http://localhost:8203/graphql"
    catalog_api_key: SecretStr = SecretStr("")
    catalog_timeout_seconds: float = Field(default=2.0, gt=0, le=30)
    catalog_max_retries: int = Field(default=2, ge=0, le=5)

    # --- Object storage (S3 API; SeaweedFS locally, ADR-0008) ---------------------------------
    storage_internal_endpoint: str = "http://localhost:8333"  # used for network calls (HEAD)
    storage_public_endpoint: str = "http://localhost:8333"  # host users reach; URLs are signed for it
    storage_access_key: str = ""
    storage_secret_key: SecretStr = SecretStr("")
    storage_bucket: str = "promoops-assets"
    storage_region: str = "us-east-1"
    asset_link_ttl_seconds: int = Field(default=300, ge=30, le=300)

    # --- API ------------------------------------------------------------------------------------
    api_audience: str = "promoops-api"

    # --- Background jobs and caching (spec 5) ---------------------------------------------------
    redis_url: str = "redis://localhost:6379/0"
    monitor_interval_seconds: int = Field(default=60, ge=10, le=3600)
    reconcile_interval_seconds: int = Field(default=120, ge=30, le=3600)
    dashboard_origins: list[str] = ["http://localhost:5180"]

    log_level: str = "INFO"

    # Observability (spec 6a). Metrics are served on their own internal port; 0 disables the server
    # (the default for processes started on a developer's host, where several would collide).
    metrics_port: int = Field(default=0, ge=0, le=65535)
    tracing_enabled: bool = False
    otlp_endpoint: str = "http://localhost:4318"

    @model_validator(mode="after")
    def _upstream_budgets_fit_tool_timeouts(self) -> Self:
        """An upstream's worst case must finish before the tool deadline; otherwise the opaque TIMEOUT hides
        the precise upstream error code (review R2b-10)."""
        for origin in self.dashboard_origins:
            # Exact http(s) origins only: never "*", "null" or a path (CORS allow-list, review R5-15).
            if not re.fullmatch(r"https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?", origin):
                raise ValueError(f"dashboard origin {origin!r} must be an exact http(s) origin")
        erp = _worst_case_seconds(self.erp_timeout_seconds, self.erp_max_retries, 2.0)
        carrier = _worst_case_seconds(
            self.carrier_timeout_seconds,
            self.carrier_max_retries,
            max(self.carrier_max_retry_after_seconds, 2.0),
        )
        if erp >= self.orders_tool_timeout_seconds:
            raise ValueError(f"ERP worst case {erp}s must be below orders_tool_timeout_seconds")
        catalog = _worst_case_seconds(self.catalog_timeout_seconds, self.catalog_max_retries, 2.0)
        if catalog >= self.catalog_tool_timeout_seconds:
            raise ValueError(f"catalog worst case {catalog}s must be below catalog_tool_timeout_seconds")
        if carrier >= self.logistics_tool_timeout_seconds:
            raise ValueError(f"carrier worst case {carrier}s must be below logistics_tool_timeout_seconds")
        return self


def _worst_case_seconds(timeout: float, retries: int, max_wait: float) -> float:
    return (1 + retries) * timeout + retries * max_wait


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg,unused-ignore]  # values come from the environment
