"""Persistence of agent runs, steps and quotes (spec 3, FR-3-6, FR-3-9)."""

import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops.agent.orchestrator import AgentRunResult, StepRecord
from promoops.db.models import AgentRun, AgentStep, Quote
from promoops.quoting.schemas import FulfillmentQuoteResult


def _utcnow() -> datetime:
    return datetime.now(UTC)


# Far beyond any run's time limit: a run still "running" after this lost its process (a pod killed during a
# rollout or scale-down), so it can never finish by itself (review R7A-07).
ABANDON_RUNS_AFTER = timedelta(hours=1)


class SqlRunRecorder:
    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], *, clock: Callable[[], datetime] = _utcnow
    ) -> None:
        self._sessions = session_factory
        self._clock = clock

    async def start(self, run: AgentRunResult, *, requested_by: str) -> None:
        async with self._sessions.begin() as session:
            # Each new run closes runs abandoned by a dead process, so status and usage counts do not drift.
            await session.execute(
                update(AgentRun)
                .where(
                    AgentRun.status == "running", AgentRun.started_at < run.started_at - ABANDON_RUNS_AFTER
                )
                .values(status="failed", error_code="ABANDONED", finished_at=run.started_at)
            )
            session.add(
                AgentRun(
                    id=run.run_id,
                    requested_by=requested_by[:255],
                    question=run.question,
                    mode=run.mode,
                    provider_label=run.provider_label[:200],
                    model=run.model[:64],
                    status="running",
                    model_turns=0,
                    tool_calls=0,
                    input_tokens=0,
                    output_tokens=0,
                    cache_creation_input_tokens=0,
                    cache_read_input_tokens=0,
                    estimated_cost_usd=0,
                    pricing_version=run.pricing_version,
                    cost_includes_unpriced_model=False,
                    ungrounded_figures=[],
                    unavailable_servers={},
                    started_at=run.started_at,
                )
            )

    async def step(self, run_id: uuid.UUID, step: StepRecord) -> None:
        async with self._sessions.begin() as session:
            session.add(
                AgentStep(
                    run_id=run_id,
                    seq=step.seq,
                    kind=step.kind,
                    name=step.name[:128],
                    outcome=step.outcome[:16],
                    error_code=step.error_code,
                    duration_ms=step.duration_ms,
                    input_tokens=step.input_tokens,
                    output_tokens=step.output_tokens,
                    arguments=dict(step.arguments),
                    created_at=self._clock(),
                )
            )

    async def finish(self, run: AgentRunResult) -> None:
        totals = run.token_totals()
        async with self._sessions.begin() as session:
            await session.execute(
                update(AgentRun)
                .where(AgentRun.id == run.run_id)
                .values(
                    status=run.status,
                    stop_reason=run.stop_reason[:64] or None,
                    error_code=run.error_code,
                    answer=run.answer,
                    model_turns=run.model_turns,
                    tool_calls=run.tool_calls,
                    estimated_cost_usd=run.estimated_cost_usd,
                    cost_includes_unpriced_model=run.cost_includes_unpriced_model,
                    ungrounded_figures=run.ungrounded_figures,
                    unavailable_servers=run.unavailable_servers,
                    finished_at=run.finished_at,
                    **totals,
                )
            )


class SqlQuoteStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = session_factory

    async def save(
        self, quote: FulfillmentQuoteResult, *, evidence: list[dict[str, Any]], run_id: uuid.UUID | None
    ) -> None:
        if quote.quote_id is None or quote.grand_total is None or quote.freight_total is None:
            raise ValueError("only feasible quotes with totals are persisted")
        if quote.expires_at is None:
            raise ValueError("a persisted quote needs an expiry")
        async with self._sessions.begin() as session:
            session.add(
                Quote(
                    id=quote.quote_id,
                    run_id=run_id,
                    sku=quote.sku,
                    product_code=quote.product_code,
                    quantity=quote.quantity,
                    decoration={
                        "method": quote.decoration_method_code,
                        "imprint_colors": quote.imprint_colors,
                        "locations": quote.locations,
                    },
                    destination_postal_code=quote.destination_postal_code,
                    required_business_days=quote.required_business_days,
                    verdict=quote.verdict,
                    merchandise_total=quote.pricing.merchandise_total,
                    freight_total=quote.freight_total,
                    grand_total=quote.grand_total,
                    currency=quote.currency,
                    pricing_version=quote.pricing.pricing_version,
                    business_date=quote.business_date,
                    created_at=quote.computed_at,
                    expires_at=quote.expires_at,
                    evidence_sha256=quote.evidence_sha256,
                    payload=quote.model_dump(mode="json"),
                    evidence=_json_safe(evidence),
                )
            )


def _json_safe(value: Any) -> Any:
    """Tool results are already JSON-shaped; this only guards against stray Decimal/date objects."""
    return json.loads(json.dumps(value, default=str))
