"""Agent runtime configuration (spec 3 §12), prefixed ``PROMOOPS_AGENT_``.

Separate from the server Settings: the agent is an MCP *client* and needs neither the JWKS nor the
issuer configuration. Anthropic credentials are resolved by the SDK itself (ANTHROPIC_API_KEY or an
`ant auth login` profile) and are never part of this configuration.
"""

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from promoops.agent.budget import RunBudget
from promoops.agent.pricing import RATES
from promoops.agent.providers.anthropic import DEFAULT_MODEL, MAX_NON_STREAMING_OUTPUT_TOKENS, Effort
from promoops.agent.toolbox import McpServerSpec
from promoops.logistics.holidays import DEFAULT_BUSINESS_HOLIDAYS

LOCAL_DB_HOST_PORT = "localhost:5433"  # docker-compose publishes postgres here (127.0.0.1 only)


class AgentSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PROMOOPS_AGENT_", extra="ignore")

    # --- LLM (ADR-0006): explicit mode, no silent fallback between modes ------------------------
    llm_mode: Literal["anthropic", "scripted"] = "scripted"
    llm_model: str = Field(default=DEFAULT_MODEL, pattern=r"^[a-z0-9][a-z0-9.-]{2,63}$")
    llm_effort: Effort = "high"
    llm_fallbacks: Literal["default", "off"] = "default"

    # --- Identity: dedicated confidential client, read scopes only (spec 3, FR-3-4) ------------
    token_url: str = "http://localhost:8180/realms/promoops/protocol/openid-connect/token"  # noqa: S105
    client_id: str = "promoops-agent"
    client_secret: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices("PROMOOPS_AGENT_CLIENT_SECRET", "AGENT_CLIENT_SECRET"),
    )

    # --- MCP servers -----------------------------------------------------------------------------
    inventory_mcp_url: str = "http://localhost:8101/mcp"
    orders_mcp_url: str = "http://localhost:8102/mcp"
    logistics_mcp_url: str = "http://localhost:8103/mcp"
    catalog_mcp_url: str = "http://localhost:8104/mcp"
    mcp_timeout_seconds: float = Field(default=30.0, gt=0, le=120)

    # --- Database (runs, steps, quotes) --------------------------------------------------------
    database_url: SecretStr | None = None
    # Local-dev convenience: with no explicit URL, connect to the compose database on the host.
    postgres_password: SecretStr = Field(default=SecretStr(""), validation_alias="POSTGRES_PASSWORD")

    # --- Business calendar: must match logistics-mcp's (spec 3 §5) -------------------------------
    business_time_zone: str = "America/New_York"
    # Same default and same override variable as logistics-mcp (review R3-03).
    business_holidays: list[date] = Field(
        default_factory=lambda: list(DEFAULT_BUSINESS_HOLIDAYS),
        validation_alias=AliasChoices("PROMOOPS_AGENT_BUSINESS_HOLIDAYS", "PROMOOPS_BUSINESS_HOLIDAYS"),
    )

    # --- Budgets (spec 3, FR-3-7) -----------------------------------------------------------------
    max_model_turns: int = 8
    max_tool_calls: int = 24
    # Non-streaming requests: the SDK refuses large max_tokens without streaming (review R3-04).
    max_output_tokens_per_turn: int = Field(default=16_000, ge=256, le=MAX_NON_STREAMING_OUTPUT_TOKENS)
    max_total_tokens: int = 400_000
    max_cost_usd: Decimal = Decimal("1.00")
    # Bounded well below ABANDON_RUNS_AFTER (agent/runs.py), which treats older "running" rows as dead.
    timeout_seconds: float = Field(default=180.0, gt=0, le=1800)

    @field_validator("llm_model")
    @classmethod
    def _model_is_priced(cls, value: str) -> str:
        # The cost budget needs a price for the configured model (review R3-02).
        if value not in RATES:
            raise ValueError(f"no pricing row for model {value!r}; add it to promoops.agent.pricing first")
        return value

    def budget(self) -> RunBudget:
        return RunBudget(
            max_model_turns=self.max_model_turns,
            max_tool_calls=self.max_tool_calls,
            max_output_tokens_per_turn=self.max_output_tokens_per_turn,
            max_total_tokens=self.max_total_tokens,
            max_cost_usd=self.max_cost_usd,
            timeout_seconds=self.timeout_seconds,
        )

    def mcp_servers(self, *, delegated: bool = False) -> list[McpServerSpec]:
        drafting = ("orders:draft", "orders:request_approval", "orders:execute") if delegated else ()
        return [
            McpServerSpec("inventory", self.inventory_mcp_url, "inventory:read"),
            McpServerSpec("orders", self.orders_mcp_url, "orders:read", drafting),
            McpServerSpec("logistics", self.logistics_mcp_url, "logistics:read"),
            McpServerSpec("catalog", self.catalog_mcp_url, "catalog:read"),
        ]

    def resolved_database_url(self) -> str:
        if self.database_url is not None:
            return self.database_url.get_secret_value()
        password = self.postgres_password.get_secret_value()
        if not password:
            raise ValueError(
                "Set PROMOOPS_AGENT_DATABASE_URL (or POSTGRES_PASSWORD for the local compose stack)."
            )
        return f"postgresql+asyncpg://promoops:{password}@{LOCAL_DB_HOST_PORT}/promoops"
