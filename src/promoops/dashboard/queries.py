"""Read models for the operations dashboard (spec 5, FR-5-5). Database reads only; every filter is a bound
parameter or a closed enum, and every list is bounded."""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from pydantic import BaseModel
from sqlalchemy import Select, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops.db.models import (
    AgentRun,
    ApprovalRequest,
    CustomerAssignment,
    JobExecution,
    OperationalAlert,
    PoExecution,
    Quote,
    ToolInvocation,
)

# Which alert kinds a scope may see (an inventory clerk does not see order alerts).
ALERT_KINDS_BY_SCOPE = {
    "inventory:read": {"LOW_STOCK", "STALE_INVENTORY"},
    "orders:read": {"ORDER_DELAYED", "ORDER_AT_RISK"},
    "logistics:read": {"SHIPMENT_EXCEPTION"},
}
ALWAYS_VISIBLE_KINDS = {"INTEGRATION_DOWN", "INTEGRATION_DEGRADED"}


def visible_alert_kinds(scopes: frozenset[str]) -> set[str]:
    kinds = set(ALWAYS_VISIBLE_KINDS)
    for scope, allowed in ALERT_KINDS_BY_SCOPE.items():
        if scope in scopes:
            kinds |= allowed
    return kinds


class AlertView(BaseModel):
    id: uuid.UUID
    kind: str
    severity: str
    subject: str
    message: str
    details: dict[str, Any]
    status: str
    source_job: str
    first_seen_at: datetime
    last_seen_at: datetime
    resolved_at: datetime | None


class IntegrationStatusView(BaseModel):
    integration: str
    status: str
    latency_ms: int | None
    error_code: str | None
    checked_at: datetime
    last_success_at: datetime | None
    recent: list[dict[str, Any]]


class JobView(BaseModel):
    id: uuid.UUID
    job_name: str
    status: str
    started_at: datetime
    finished_at: datetime | None
    duration_ms: int | None
    error_code: str | None
    summary: dict[str, Any]


class ToolInvocationView(BaseModel):
    id: uuid.UUID
    occurred_at: datetime
    server_name: str
    tool_name: str
    subject: str | None
    client_id: str | None
    outcome: str
    error_code: str | None
    duration_ms: int
    correlation_id: str | None


class DecisionView(BaseModel):
    approval_id: uuid.UUID
    requester: str
    status: str
    amount: Decimal
    currency: str
    created_at: datetime
    decided_by: str | None
    decided_at: datetime | None
    decision_note: str | None
    execution_status: str | None
    erp_purchase_order_number: str | None


class RunSummaryView(BaseModel):
    run_id: uuid.UUID
    requested_by: str
    question: str
    status: str
    mode: str
    model: str
    model_turns: int
    tool_calls: int
    input_tokens: int
    output_tokens: int
    estimated_cost_usd: Decimal
    started_at: datetime
    duration_ms: int | None
    quote_ids: list[uuid.UUID]


class UsageTotals(BaseModel):
    runs: int
    model_requests: int
    tool_invocations: int
    input_tokens: int
    output_tokens: int
    cache_read_input_tokens: int
    estimated_cost_usd: Decimal
    avg_duration_ms: int | None
    p95_duration_ms: int | None


class UsageView(BaseModel):
    window_days: int
    totals: UsageTotals
    by_status: dict[str, int]
    by_model: list[dict[str, Any]]
    daily: list[dict[str, Any]]
    recent: list[RunSummaryView]
    pricing_note: str


def _alert(a: OperationalAlert) -> AlertView:
    return AlertView.model_validate(a, from_attributes=True)


class DashboardQueries:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def alerts(
        self, kinds: set[str], *, status: str | None = "OPEN", limit: int = 100
    ) -> list[AlertView]:
        stmt = select(OperationalAlert).where(OperationalAlert.kind.in_(kinds))
        if status:
            stmt = stmt.where(OperationalAlert.status == status)
        stmt = stmt.order_by(OperationalAlert.last_seen_at.desc()).limit(limit)
        async with self._sessions() as s:
            return [_alert(a) for a in (await s.execute(stmt)).scalars().all()]

    async def alert_counts(self, kinds: set[str]) -> dict[str, int]:
        stmt = (
            select(OperationalAlert.kind, func.count())
            .where(OperationalAlert.status == "OPEN", OperationalAlert.kind.in_(kinds))
            .group_by(OperationalAlert.kind)
        )
        async with self._sessions() as s:
            return {k: int(n) for k, n in (await s.execute(stmt)).all()}

    async def latest_job(self, job_name: str, *, succeeded_only: bool = True) -> JobView | None:
        stmt = select(JobExecution).where(JobExecution.job_name == job_name)
        if succeeded_only:
            stmt = stmt.where(JobExecution.status == "SUCCEEDED")
        stmt = stmt.order_by(JobExecution.started_at.desc()).limit(1)
        async with self._sessions() as s:
            row = (await s.execute(stmt)).scalar_one_or_none()
        return JobView.model_validate(row, from_attributes=True) if row else None

    async def jobs(self, limit: int = 60) -> list[JobView]:
        stmt = select(JobExecution).order_by(JobExecution.started_at.desc()).limit(limit)
        async with self._sessions() as s:
            return [
                JobView.model_validate(r, from_attributes=True)
                for r in (await s.execute(stmt)).scalars().all()
            ]

    async def latest_jobs(self, names: Sequence[str], *, succeeded_only: bool) -> dict[str, JobView]:
        """The latest run of each job in one round trip: a LATERAL lookup per name on (job_name, started_at),
        instead of one query per job (spec 7a; docs/performance/DATABASE.md)."""
        status_filter = "AND j.status = 'SUCCEEDED'" if succeeded_only else ""
        sql = text(f"""
            SELECT j.* FROM unnest(CAST(:names AS text[])) AS n(name)
            CROSS JOIN LATERAL (
                SELECT * FROM job_executions j WHERE j.job_name = n.name {status_filter}
                ORDER BY j.started_at DESC LIMIT 1
            ) j
        """)  # noqa: S608 - status_filter is one of two constants; names are a bound parameter
        async with self._sessions() as s:
            rows = (await s.execute(sql, {"names": list(names)})).mappings().all()
        return {r["job_name"]: JobView.model_validate(dict(r)) for r in rows}

    async def integrations(self, history: int = 12) -> list[IntegrationStatusView]:
        """The latest `history` checks of every integration in one query. A loose index scan (recursive CTE
        over (integration, checked_at)) finds the names, so the cost follows the number of integrations,
        not the length of the history: measured 1.1 ms on 25k checks, against 5.4 ms for DISTINCT plus one
        query per integration and 26 ms for a windowed variant (docs/performance/DATABASE.md)."""
        sql = text("""
            WITH RECURSIVE names AS (
                (SELECT integration FROM integration_checks ORDER BY integration LIMIT 1)
                UNION ALL
                SELECT (SELECT i.integration FROM integration_checks i
                        WHERE i.integration > names.integration ORDER BY i.integration LIMIT 1)
                FROM names WHERE names.integration IS NOT NULL
            )
            SELECT c.* FROM names CROSS JOIN LATERAL (
                SELECT * FROM integration_checks c WHERE c.integration = names.integration
                ORDER BY c.checked_at DESC LIMIT :history
            ) c
            WHERE names.integration IS NOT NULL
            ORDER BY c.integration, c.checked_at DESC
        """)
        async with self._sessions() as s:
            rows = (await s.execute(sql, {"history": history})).mappings().all()
        grouped: dict[str, list[Any]] = {}
        for r in rows:
            grouped.setdefault(r["integration"], []).append(r)
        out = []
        for name, checks in grouped.items():
            latest = checks[0]
            out.append(
                IntegrationStatusView(
                    integration=name,
                    status=latest["status"],
                    latency_ms=latest["latency_ms"],
                    error_code=latest["error_code"],
                    checked_at=latest["checked_at"],
                    last_success_at=latest["last_success_at"],
                    recent=[
                        {
                            "status": c["status"],
                            "latency_ms": c["latency_ms"],
                            "checked_at": c["checked_at"].isoformat(),
                        }
                        for c in checks
                    ],
                )
            )
        return out

    async def count_pending(self) -> int:
        """For the `promoops_pending_approvals` gauge (spec 6a)."""
        return await self.pending_approvals(datetime.now(UTC))

    async def pending_approvals(self, now: datetime) -> int:
        stmt = select(func.count()).where(
            ApprovalRequest.status == "PENDING", ApprovalRequest.expires_at > now
        )
        async with self._sessions() as s:
            return int((await s.execute(stmt)).scalar_one())

    async def tool_invocations(
        self, *, outcome: str | None, tool: str | None, correlation_id: str | None, limit: int
    ) -> list[ToolInvocationView]:
        stmt = select(ToolInvocation)
        if outcome:
            stmt = stmt.where(ToolInvocation.outcome == outcome)
        if tool:
            stmt = stmt.where(ToolInvocation.tool_name == tool)
        if correlation_id:
            stmt = stmt.where(ToolInvocation.correlation_id == correlation_id)
        stmt = stmt.order_by(ToolInvocation.occurred_at.desc()).limit(limit)
        async with self._sessions() as s:
            return [
                ToolInvocationView.model_validate(r, from_attributes=True)
                for r in (await s.execute(stmt)).scalars().all()
            ]

    async def decisions(self, limit: int) -> list[DecisionView]:
        stmt = (
            select(ApprovalRequest, PoExecution)
            .outerjoin(PoExecution, PoExecution.approval_id == ApprovalRequest.id)
            .order_by(ApprovalRequest.created_at.desc())
            .limit(limit)
        )
        async with self._sessions() as s:
            rows = (await s.execute(stmt)).all()
        return [
            DecisionView(
                approval_id=a.id,
                requester=a.requester,
                status=a.status,
                amount=a.amount,
                currency=a.currency,
                created_at=a.created_at,
                decided_by=a.decided_by,
                decided_at=a.decided_at,
                decision_note=a.decision_note,
                execution_status=e.status if e else None,
                erp_purchase_order_number=e.erp_purchase_order_number if e else None,
            )
            for a, e in rows
        ]

    async def executions_for(self, approval_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, PoExecution]:
        if not approval_ids:
            return {}
        async with self._sessions() as s:
            rows = (
                (await s.execute(select(PoExecution).where(PoExecution.approval_id.in_(list(approval_ids)))))
                .scalars()
                .all()
            )
        return {r.approval_id: r for r in rows}

    async def executions_for_po(self, purchase_order_number: str) -> list[PoExecution]:
        async with self._sessions() as s:
            stmt = select(PoExecution).where(PoExecution.erp_purchase_order_number == purchase_order_number)
            return list((await s.execute(stmt)).scalars().all())

    async def customers(self, subject: str) -> list[dict[str, str]]:
        stmt = (
            select(CustomerAssignment)
            .where(CustomerAssignment.subject == subject)
            .order_by(CustomerAssignment.customer_number)
        )
        async with self._sessions() as s:
            return [
                {"customer_number": r.customer_number, "customer_name": r.customer_name}
                for r in (await s.execute(stmt)).scalars().all()
            ]

    def _runs(self, since: datetime) -> Select[Any]:
        return select(AgentRun).where(AgentRun.started_at >= since)

    async def own_runs(self, owner: str, limit: int = 50) -> list[RunSummaryView]:
        stmt = (
            select(AgentRun)
            .where(AgentRun.requested_by == owner)
            .order_by(AgentRun.started_at.desc())
            .limit(limit)
        )
        return await self._summaries(stmt)

    async def _summaries(self, stmt: Select[Any]) -> list[RunSummaryView]:
        async with self._sessions() as s:
            runs = (await s.execute(stmt)).scalars().all()
            ids = [r.id for r in runs]
            quotes: dict[uuid.UUID, list[uuid.UUID]] = {}
            if ids:
                for q_id, run_id in (
                    await s.execute(select(Quote.id, Quote.run_id).where(Quote.run_id.in_(ids)))
                ).all():
                    if run_id is not None:
                        quotes.setdefault(run_id, []).append(q_id)
        return [
            RunSummaryView(
                run_id=r.id,
                requested_by=r.requested_by,
                question=r.question,
                status=r.status,
                mode=r.mode,
                model=r.model,
                model_turns=r.model_turns,
                tool_calls=r.tool_calls,
                input_tokens=r.input_tokens,
                output_tokens=r.output_tokens,
                estimated_cost_usd=r.estimated_cost_usd,
                started_at=r.started_at,
                duration_ms=int((r.finished_at - r.started_at).total_seconds() * 1000)
                if r.finished_at
                else None,
                quote_ids=quotes.get(r.id, []),
            )
            for r in runs
        ]

    async def usage(self, *, days: int, now: datetime | None = None) -> UsageView:
        now = now or datetime.now(UTC)
        since = now - timedelta(days=days)
        async with self._sessions() as s:
            runs = (await s.execute(self._runs(since))).scalars().all()
        durations = sorted(
            int((r.finished_at - r.started_at).total_seconds() * 1000) for r in runs if r.finished_at
        )
        by_status: dict[str, int] = {}
        by_model: dict[tuple[str, str], dict[str, Any]] = {}
        daily: dict[str, dict[str, Any]] = {}
        for r in runs:
            by_status[r.status] = by_status.get(r.status, 0) + 1
            m = by_model.setdefault(
                (r.mode, r.model),
                {
                    "mode": r.mode,
                    "model": r.model,
                    "runs": 0,
                    "estimated_cost_usd": Decimal(0),
                    "output_tokens": 0,
                },
            )
            m["runs"] += 1
            m["estimated_cost_usd"] += r.estimated_cost_usd
            m["output_tokens"] += r.output_tokens
            d = daily.setdefault(
                r.started_at.date().isoformat(),
                {
                    "date": r.started_at.date().isoformat(),
                    "runs": 0,
                    "tool_invocations": 0,
                    "estimated_cost_usd": Decimal(0),
                },
            )
            d["runs"] += 1
            d["tool_invocations"] += r.tool_calls
            d["estimated_cost_usd"] += r.estimated_cost_usd
        totals = UsageTotals(
            runs=len(runs),
            model_requests=sum(r.model_turns for r in runs),
            tool_invocations=sum(r.tool_calls for r in runs),
            input_tokens=sum(r.input_tokens for r in runs),
            output_tokens=sum(r.output_tokens for r in runs),
            cache_read_input_tokens=sum(r.cache_read_input_tokens for r in runs),
            estimated_cost_usd=sum((r.estimated_cost_usd for r in runs), Decimal(0)),
            avg_duration_ms=int(sum(durations) / len(durations)) if durations else None,
            p95_duration_ms=durations[min(len(durations) - 1, int(len(durations) * 0.95))]
            if durations
            else None,
        )
        recent = await self._summaries(
            select(AgentRun)
            .where(AgentRun.started_at >= since)
            .order_by(AgentRun.started_at.desc())
            .limit(50)
        )
        return UsageView(
            window_days=days,
            totals=totals,
            by_status=by_status,
            by_model=[{**v, "estimated_cost_usd": str(v["estimated_cost_usd"])} for v in by_model.values()],
            daily=[
                {**v, "estimated_cost_usd": str(v["estimated_cost_usd"])} for _, v in sorted(daily.items())
            ],
            recent=recent,
            pricing_note="Estimated from a versioned pricing table; scripted (simulated) runs cost nothing.",
        )
