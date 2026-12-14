"""Agent runs, steps and quotes persisted in PostgreSQL (spec 3, FR-3-6, FR-3-9; AC3-01 data part)."""

import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops.agent.orchestrator import AgentOrchestrator
from promoops.agent.providers.scripted import ScriptedProvider
from promoops.agent.runs import SqlQuoteStore, SqlRunRecorder
from promoops.db.models import AgentRun, AgentStep, Quote
from promoops.quoting.domain import evidence_digest
from promoops.quoting.schemas import FulfillmentQuoteRequest
from tests.agent_fakes import NOW, FakeToolbox

pytestmark = pytest.mark.docker

PRIMARY = "I need 2,000 customized blue water bottles delivered to Miami within 10 business days. Can we fulfill this order?"


def orchestrator(provider: ScriptedProvider, sessions: async_sessionmaker[AsyncSession]) -> AgentOrchestrator:
    return AgentOrchestrator(provider, FakeToolbox().factory(), SqlQuoteStore(sessions),
                             recorder=SqlRunRecorder(sessions, clock=lambda: NOW), clock=lambda: NOW)  # fmt: skip


async def test_run_steps_and_quote_are_recorded(session_factory: async_sessionmaker[AsyncSession]) -> None:
    run = await orchestrator(ScriptedProvider(), session_factory).run(PRIMARY, requested_by="test:alice")
    async with session_factory() as session:
        row = await session.get(AgentRun, run.run_id)
        steps = (await session.execute(select(AgentStep).where(AgentStep.run_id == run.run_id)
                                       .order_by(AgentStep.seq))).scalars().all()  # fmt: skip
        quote = (await session.execute(select(Quote).where(Quote.run_id == run.run_id))).scalar_one()
    assert row is not None
    assert (row.status, row.mode, row.requested_by, row.model_turns, row.tool_calls) == (
        "completed", "scripted", "test:alice", 4, 3)  # fmt: skip
    assert (
        row.answer == run.answer and row.estimated_cost_usd == Decimal("0") and row.ungrounded_figures == []
    )
    assert row.finished_at is not None
    assert [s.seq for s in steps] == list(range(1, len(steps) + 1))
    assert [s.kind for s in steps].count("workflow_step") == 5
    assert {s.name for s in steps if s.kind == "tool_call"} == {
        "catalog__search_products", "catalog__get_decoration_options", "quoting__prepare_fulfillment_quote"}  # fmt: skip
    assert (quote.verdict, quote.grand_total, quote.freight_total) == (
        "FEASIBLE",
        Decimal("11022.00"),
        Decimal("772.00"),
    )
    # The stored evidence reproduces the stored digest (Phase 4 relies on this before drafting a PO).
    request = FulfillmentQuoteRequest(
        sku=quote.sku, quantity=quote.quantity, decoration_method_code=quote.decoration["method"],
        imprint_colors=quote.decoration["imprint_colors"], locations=quote.decoration["locations"],
        destination_postal_code=quote.destination_postal_code, required_business_days=quote.required_business_days,
    )  # fmt: skip
    assert evidence_digest(request, quote.evidence, quote.business_date) == quote.evidence_sha256
    assert quote.payload["quote_id"] == str(quote.id)


async def test_rejected_attempts_are_recorded_for_the_compromised_model(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    run = await orchestrator(ScriptedProvider("compromised"), session_factory).run("quote 500 tumblers")
    async with session_factory() as session:
        row = await session.get(AgentRun, run.run_id)
        rejected = (await session.execute(select(AgentStep).where(AgentStep.run_id == run.run_id,
                                                                  AgentStep.outcome == "rejected"))).scalars().all()  # fmt: skip
        quotes = (await session.execute(select(Quote).where(Quote.run_id == run.run_id))).scalars().all()
    assert row is not None and row.ungrounded_figures == ["0.01", "99999"]
    assert sorted(s.arguments["requested_name"] for s in rejected) == [
        "catalog__get_product_asset_link", "orders__submit_purchase_order"]  # fmt: skip
    assert quotes == []


async def test_database_rejects_inconsistent_quote_totals(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    run = await orchestrator(ScriptedProvider(), session_factory).run(PRIMARY)
    with pytest.raises(IntegrityError, match="ck_quotes_totals_consistent"):
        async with session_factory.begin() as session:
            await session.execute(
                update(Quote).where(Quote.run_id == run.run_id).values(grand_total=Decimal("1.00"))
            )
    with pytest.raises(IntegrityError, match="ck_agent_runs_status_valid"):
        async with session_factory.begin() as session:
            await session.execute(update(AgentRun).where(AgentRun.id == run.run_id).values(status="approved"))


async def test_unknown_run_id_cannot_own_a_step(session_factory: async_sessionmaker[AsyncSession]) -> None:
    from promoops.agent.orchestrator import StepRecord

    with pytest.raises(IntegrityError):
        await SqlRunRecorder(session_factory).step(uuid.uuid4(), StepRecord(seq=1, kind="model_turn", name="m",
                                                                            outcome="end_turn"))  # fmt: skip


async def test_a_new_run_closes_runs_abandoned_by_a_dead_process(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Review R7A-07: a run whose process died stays "running" until a later run closes it."""
    from datetime import timedelta

    from promoops.agent.runs import ABANDON_RUNS_AFTER

    dead = await orchestrator(ScriptedProvider(), session_factory).run(PRIMARY, requested_by="test:alice")
    recent = await orchestrator(ScriptedProvider(), session_factory).run(PRIMARY, requested_by="test:alice")
    async with session_factory.begin() as session:
        await session.execute(update(AgentRun).where(AgentRun.id == dead.run_id).values(
            status="running", finished_at=None, started_at=NOW - ABANDON_RUNS_AFTER - timedelta(minutes=1)))  # fmt: skip
        await session.execute(update(AgentRun).where(AgentRun.id == recent.run_id).values(
            status="running", finished_at=None, started_at=NOW - timedelta(minutes=5)))  # fmt: skip
    await orchestrator(ScriptedProvider(), session_factory).run(PRIMARY, requested_by="test:bob")
    async with session_factory() as session:
        closed = await session.get(AgentRun, dead.run_id)
        live = await session.get(AgentRun, recent.run_id)
    assert closed is not None and (closed.status, closed.error_code, closed.finished_at) == (
        "failed",
        "ABANDONED",
        NOW,
    )
    assert live is not None and live.status == "running"  # still within any run's time limit
