"""Live LLM test (spec 3 §4, §11): the primary scenario on Claude through the real compose stack.

PAID and opt-in. Never part of `make test`. Run only after a human approves the spend:

    PROMOOPS_LIVE_LLM=1 uv run --env-file .env pytest -m live_llm tests/live -s

Credentials come from the SDK's own resolution (ANTHROPIC_API_KEY or an `ant auth login` profile).
Budget: the run's cost budget (default $1.00) is checked before every turn and before any tool runs.
Attempts the SDK aborts (timeouts, retries) report no usage, so actual spend can exceed the estimate slightly.
"""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from anthropic import AsyncAnthropic

from promoops.agent.__main__ import summary
from promoops.agent.config import AgentSettings
from promoops.agent.orchestrator import AgentOrchestrator, Toolbox
from promoops.agent.providers.anthropic import AnthropicProvider
from promoops.agent.runs import SqlQuoteStore, SqlRunRecorder
from promoops.agent.toolbox import ClientCredentialsTokenSource, McpToolbox
from promoops.db.session import create_engine, create_session_factory

pytestmark = pytest.mark.live_llm

PRIMARY = "I need 2,000 customized blue water bottles delivered to Miami within 10 business days. Can we fulfill this order?"


async def test_primary_scenario_on_claude() -> None:
    if os.environ.get("PROMOOPS_LIVE_LLM") != "1":
        pytest.skip("paid test: set PROMOOPS_LIVE_LLM=1 after approval")
    settings = AgentSettings()
    provider = AnthropicProvider(AsyncAnthropic(max_retries=2, timeout=120.0), model=settings.llm_model,
                                 effort=settings.llm_effort, fallbacks=settings.llm_fallbacks == "default")  # fmt: skip
    await provider.preflight()
    engine = create_engine(settings.resolved_database_url(), pool_size=2)
    sessions = create_session_factory(engine)
    tokens = ClientCredentialsTokenSource(settings.token_url, settings.client_id,
                                          settings.client_secret.get_secret_value())  # fmt: skip

    @asynccontextmanager
    async def toolbox(correlation_id: str) -> AsyncIterator[Toolbox]:
        async with McpToolbox.connect(settings.mcp_servers(), tokens, correlation_id=correlation_id) as box:
            yield box

    try:
        run = await AgentOrchestrator(provider, toolbox, SqlQuoteStore(sessions), budget=settings.budget(),
                                      recorder=SqlRunRecorder(sessions)).run(PRIMARY, requested_by="live-test")  # fmt: skip
    finally:
        await engine.dispose()
    print(summary(run))
    assert run.status == "completed", run.answer
    # The model must have used the deterministic workflow, and every figure must be grounded.
    assert any(s.name == "quoting__prepare_fulfillment_quote" for s in run.steps), "no quote workflow call"
    [quote] = run.quotes
    assert str(quote.grand_total) in run.answer.replace(",", "")
    assert run.ungrounded_figures == [], run.ungrounded_figures
