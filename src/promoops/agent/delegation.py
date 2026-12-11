"""User-delegated agent runs for the API (spec 4a, FR-4a-5..7).

The API passes the caller's own token as the RFC 8693 *subject token*; the agent exchanges it for one
single-scope token per MCP server. Runs are recorded as `user:<sub>` and readable only by that user.
"""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops.agent.config import AgentSettings
from promoops.agent.orchestrator import AgentOrchestrator, AgentRunResult, Toolbox
from promoops.agent.providers.base import LLMProvider
from promoops.agent.runs import SqlQuoteStore, SqlRunRecorder
from promoops.agent.toolbox import ExchangeTokenSource, McpToolbox
from promoops.db.models import AgentRun, AgentStep, Quote
from promoops.logistics.calendar import BusinessCalendar


class DelegatedAgentRunner:
    def __init__(
        self, settings: AgentSettings, sessions: async_sessionmaker[AsyncSession], provider: LLMProvider
    ) -> None:
        self._settings = settings
        self._sessions = sessions
        self._provider = provider

    @property
    def timeout_seconds(self) -> float:
        return self._settings.timeout_seconds

    async def run(self, question: str, *, requested_by: str, subject_token: str) -> AgentRunResult:
        s = self._settings
        tokens = ExchangeTokenSource(
            s.token_url,
            s.client_id,
            s.client_secret.get_secret_value(),
            subject_token,
            min_validity_seconds=s.timeout_seconds + 30,
        )

        @asynccontextmanager
        async def toolbox(correlation_id: str) -> AsyncIterator[Toolbox]:
            async with McpToolbox.connect(
                s.mcp_servers(delegated=True),
                tokens,
                correlation_id=correlation_id,
                timeout_seconds=s.mcp_timeout_seconds,
            ) as box:
                yield box

        orchestrator = AgentOrchestrator(
            self._provider,
            toolbox,
            SqlQuoteStore(self._sessions),
            budget=s.budget(),
            recorder=SqlRunRecorder(self._sessions),
            calendar=BusinessCalendar.with_holidays(s.business_holidays),
            business_time_zone=s.business_time_zone,
        )
        return await orchestrator.run(question, requested_by=requested_by)


@dataclass(frozen=True)
class StoredStep:
    seq: int
    kind: str
    name: str
    outcome: str
    error_code: str | None
    duration_ms: int


@dataclass(frozen=True)
class StoredQuote:
    quote_id: uuid.UUID | None
    verdict: str
    grand_total: Decimal | None
    currency: str
    expires_at: datetime | None


@dataclass(frozen=True)
class StoredRun:
    run: AgentRun
    steps: list[StoredStep]
    quotes: list[StoredQuote] = field(default_factory=list)


class SqlRunReader:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def get(self, run_id: uuid.UUID, *, requested_by: str) -> StoredRun | None:
        """Ownership is part of the query (FR-4a-7): another user's run is indistinguishable from none."""
        async with self._sessions() as session:
            run = (
                await session.execute(
                    select(AgentRun).where(AgentRun.id == run_id, AgentRun.requested_by == requested_by)
                )
            ).scalar_one_or_none()
            if run is None:
                return None
            steps = (
                (
                    await session.execute(
                        select(AgentStep).where(AgentStep.run_id == run_id).order_by(AgentStep.seq)
                    )
                )
                .scalars()
                .all()
            )
            quotes = (
                (
                    await session.execute(
                        select(Quote).where(Quote.run_id == run_id).order_by(Quote.created_at)
                    )
                )
                .scalars()
                .all()
            )
        return StoredRun(
            run,
            [StoredStep(s.seq, s.kind, s.name, s.outcome, s.error_code, s.duration_ms) for s in steps],
            [StoredQuote(q.id, q.verdict, q.grand_total, q.currency, q.expires_at) for q in quotes],
        )
