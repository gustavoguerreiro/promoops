"""CLI: ``promoops-agent ask "<question>"`` (spec 3, FR-3-11). Run against the compose stack (make up + seed).

Prints the answer, the deterministic quote figures and a run summary. In scripted mode nothing is sent
to an LLM provider; in anthropic mode the question and tool results go to the Anthropic API.
"""

import argparse
import asyncio
import json
import sys
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager

from anthropic import AsyncAnthropic

from promoops.agent.config import AgentSettings
from promoops.agent.orchestrator import AgentOrchestrator, AgentRunResult, Toolbox
from promoops.agent.providers.anthropic import AnthropicProvider
from promoops.agent.providers.base import LLMProvider, ProviderError
from promoops.agent.providers.scripted import ScriptedProvider
from promoops.agent.runs import SqlQuoteStore, SqlRunRecorder
from promoops.agent.toolbox import ClientCredentialsTokenSource, McpToolbox
from promoops.db.session import create_engine, create_session_factory
from promoops.log import configure_logging
from promoops.logistics.calendar import BusinessCalendar


async def build_provider(settings: AgentSettings, scenario: str | None) -> LLMProvider:
    if settings.llm_mode == "scripted":
        return ScriptedProvider(scenario)
    if scenario is not None:
        raise SystemExit("--scenario applies to the scripted provider only.")
    provider = AnthropicProvider(
        # The run timeout bounds the wall clock; one SDK retry at most (review R3-04).
        AsyncAnthropic(max_retries=1, timeout=settings.timeout_seconds),
        model=settings.llm_model,
        effort=settings.llm_effort,
        fallbacks=settings.llm_fallbacks == "default",
    )
    await provider.preflight()  # fail fast on missing credentials or an unknown model (no tokens billed)
    return provider


def summary(run: AgentRunResult) -> str:
    totals = run.token_totals()
    lines = [run.answer, ""]
    for q in run.quotes:
        lines += [
            "--- Deterministic quote (computed by code, not by the model) ---",
            f"quote_id={q.quote_id} verdict={q.verdict} reasons={','.join(q.reasons) or '-'}",
            f"merchandise={q.pricing.merchandise_total} freight={q.freight_total} "
            f"grand_total={q.grand_total} {q.currency} expires_at={q.expires_at}",
            f"evidence_sha256={q.evidence_sha256}",
            "",
        ]
    lines += [
        "--- Run ---",
        f"run_id={run.run_id} status={run.status}" + (f" error={run.error_code}" if run.error_code else ""),
        f"provider: {run.provider_label}",
        f"model turns={run.model_turns} tool calls={run.tool_calls} tokens in={totals['input_tokens']} "
        f"out={totals['output_tokens']} cache write={totals['cache_creation_input_tokens']} "
        f"cache read={totals['cache_read_input_tokens']}",
        f"estimated cost=${run.estimated_cost_usd} (pricing {run.pricing_version}"
        + (
            ", includes an unpriced model at the highest known rate"
            if run.cost_includes_unpriced_model
            else ""
        )
        + ")",
    ]
    if run.unavailable_servers:
        lines.append(f"unavailable MCP servers: {', '.join(sorted(run.unavailable_servers))}")
    if run.ungrounded_figures:
        lines.append(
            "WARNING ungrounded figures (not found in any trusted tool result): "
            + ", ".join(run.ungrounded_figures)
        )
    return "\n".join(lines)


async def ask(question: str, *, scenario: str | None, as_json: bool) -> int:
    settings = AgentSettings()
    if not settings.client_secret.get_secret_value():
        raise SystemExit("AGENT_CLIENT_SECRET is not set: run `make bootstrap` and use `make agent`.")
    try:
        provider = await build_provider(settings, scenario)
    except ProviderError as exc:
        print(f"LLM provider not usable: {exc.code} ({exc.message})", file=sys.stderr)
        return 2
    engine = create_engine(settings.resolved_database_url(), pool_size=2)
    sessions = create_session_factory(engine)
    tokens = ClientCredentialsTokenSource(
        settings.token_url,
        settings.client_id,
        settings.client_secret.get_secret_value(),
        min_validity_seconds=settings.timeout_seconds + 30,
    )

    @asynccontextmanager
    async def toolbox(correlation_id: str) -> AsyncIterator[Toolbox]:
        async with McpToolbox.connect(
            settings.mcp_servers(),
            tokens,
            correlation_id=correlation_id,
            timeout_seconds=settings.mcp_timeout_seconds,
        ) as box:
            yield box

    orchestrator = AgentOrchestrator(
        provider,
        toolbox,
        SqlQuoteStore(sessions),
        budget=settings.budget(),
        recorder=SqlRunRecorder(sessions),
        calendar=BusinessCalendar.with_holidays(settings.business_holidays),
        business_time_zone=settings.business_time_zone,
    )
    try:
        run = await orchestrator.run(question, requested_by=f"cli:{settings.client_id}")
    finally:
        await engine.dispose()
    if as_json:
        body = {
            "run_id": str(run.run_id),
            "status": run.status,
            "answer": run.answer,
            "quotes": [q.model_dump(mode="json") for q in run.quotes],
            "ungrounded_figures": run.ungrounded_figures,
            "estimated_cost_usd": str(run.estimated_cost_usd),
            **run.token_totals(),
        }
        print(json.dumps(body, indent=2))
    else:
        print(summary(run))
    return 0 if run.status in ("completed", "unsupported") else 1


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="promoops-agent", description="Ask the PromoOps agent a question.")
    sub = parser.add_subparsers(dest="command", required=True)
    ask_cmd = sub.add_parser("ask", help="Ask one question.")
    ask_cmd.add_argument("question")
    ask_cmd.add_argument(
        "--scenario",
        choices=["primary", "order_status", "draft", "execute", "compromised"],
        default=None,
        help="Scripted provider only: force a scenario (e.g. the compromised-model test).",
    )
    ask_cmd.add_argument("--json", action="store_true", help="Machine-readable output.")
    args = parser.parse_args(argv)
    configure_logging("WARNING")
    sys.exit(asyncio.run(ask(args.question, scenario=args.scenario, as_json=args.json)))


if __name__ == "__main__":
    main()
