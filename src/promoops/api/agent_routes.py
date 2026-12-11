"""API routes for user-delegated agent runs (spec 4a, FR-4a-6, FR-4a-7)."""

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Protocol

from fastapi import Depends, FastAPI
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, StringConstraints

from promoops.agent.delegation import StoredRun
from promoops.agent.orchestrator import AgentRunResult
from promoops.security.jwt import Principal
from promoops.security.scopes import AGENT_RUN

# Clients through which a *person* logs in (spec 4a, FR-4a-4). Service accounts never qualify.
HUMAN_CLIENTS = frozenset({"promoops-web", "promoops-e2e-login"})
MAX_CONCURRENT_RUNS = 4
# One person cannot hold every slot (cost and fairness, review R4a-06).
MAX_RUNS_PER_USER = 2
# The subject token is exchanged when the run connects, so it only needs to survive that phase. Exchanged
# tokens are fresh (5 min, bounded by the user's SSO session), not capped by it (review R4a-01).
MIN_SUBJECT_VALIDITY_SECONDS = 30

_bearer = HTTPBearer(auto_error=False)


class AgentRunner(Protocol):
    @property
    def timeout_seconds(self) -> float: ...

    async def run(self, question: str, *, requested_by: str, subject_token: str) -> AgentRunResult: ...


class AgentRunReader(Protocol):
    async def get(self, run_id: uuid.UUID, *, requested_by: str) -> StoredRun | None: ...


class AgentRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Stripped before the length check: a blank question is a 422, not a 500 (review R4a-03).
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class QuoteRef(BaseModel):
    quote_id: uuid.UUID | None
    verdict: str
    grand_total: Decimal | None
    currency: str
    expires_at: datetime | None


class StepView(BaseModel):
    seq: int
    kind: str
    name: str
    outcome: str
    error_code: str | None
    duration_ms: int


class AgentRunView(BaseModel):
    run_id: uuid.UUID
    status: str
    answer: str
    mode: str
    provider_label: str
    quotes: list[QuoteRef] = []
    ungrounded_figures: list[str]
    unavailable_servers: dict[str, str]
    estimated_cost_usd: Decimal
    model_turns: int
    tool_calls: int
    input_tokens: int
    output_tokens: int
    steps: list[StepView] = []


def owner_of(p: Principal) -> str:
    return f"user:{p.subject}"


def view_of(run: AgentRunResult) -> AgentRunView:
    totals = run.token_totals()
    return AgentRunView(
        run_id=run.run_id,
        status=run.status,
        answer=run.answer,
        mode=run.mode,
        provider_label=run.provider_label,
        quotes=[
            QuoteRef(
                quote_id=q.quote_id,
                verdict=q.verdict,
                grand_total=q.grand_total,
                currency=q.currency,
                expires_at=q.expires_at,
            )
            for q in run.quotes
        ],
        ungrounded_figures=run.ungrounded_figures,
        unavailable_servers=run.unavailable_servers,
        estimated_cost_usd=run.estimated_cost_usd,
        model_turns=run.model_turns,
        tool_calls=run.tool_calls,
        input_tokens=totals["input_tokens"],
        output_tokens=totals["output_tokens"],
    )


def register_agent_routes(
    app: FastAPI,
    *,
    scoped: Callable[..., Callable[..., Awaitable[Principal]]],
    problem: Callable[..., Exception],
    runner: AgentRunner,
    reader: AgentRunReader,
    max_concurrent: int = MAX_CONCURRENT_RUNS,
    max_per_user: int = MAX_RUNS_PER_USER,
    clock: Callable[[], float] = time.time,
) -> None:
    slots = asyncio.Semaphore(max_concurrent)
    active: dict[str, int] = {}
    requires_agent_run = scoped(AGENT_RUN)

    @app.post("/api/v1/agent/runs", response_model=AgentRunView, tags=["agent"],
              summary="Ask the agent, acting as the caller (delegated tokens)")  # fmt: skip
    async def create_run(
        body: AgentRunRequest,
        p: Annotated[Principal, Depends(requires_agent_run)],
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> AgentRunView:
        if p.client_id not in HUMAN_CLIENTS:
            raise problem(403, "HUMAN_TOKEN_REQUIRED", "Agent runs must be started by a person.")
        if p.expires_at - clock() < MIN_SUBJECT_VALIDITY_SECONDS:
            challenge = {
                "WWW-Authenticate": 'Bearer error="invalid_token", error_description="expires too soon"'
            }
            raise problem(
                401, "TOKEN_EXPIRES_TOO_SOON", "Your token expires too soon; refresh it and retry.", challenge
            )
        if credentials is None:  # pragma: no cover - the principal dependency already required it
            raise problem(401, "UNAUTHENTICATED", "Bearer token required.")
        owner = owner_of(p)
        # No await between these checks and the increments below, so they are race-free in one event loop.
        if slots.locked() or active.get(owner, 0) >= max_per_user:
            raise problem(429, "AGENT_BUSY", "Too many agent runs in progress; retry shortly.")
        active[owner] = active.get(owner, 0) + 1
        try:
            async with slots:
                run = await runner.run(
                    body.question, requested_by=owner, subject_token=credentials.credentials
                )
        finally:
            active[owner] -= 1
            if not active[owner]:
                del active[owner]
        return view_of(run)

    @app.get("/api/v1/agent/runs/{run_id}", response_model=AgentRunView, tags=["agent"],
             summary="Read one of your own agent runs")  # fmt: skip
    async def read_run(
        run_id: uuid.UUID, p: Annotated[Principal, Depends(requires_agent_run)]
    ) -> AgentRunView:
        stored = await reader.get(run_id, requested_by=owner_of(p))
        if stored is None:
            raise problem(404, "NOT_FOUND", "No such agent run.")
        r = stored.run
        return AgentRunView(
            run_id=r.id, status=r.status, answer=r.answer or "", mode=r.mode, provider_label=r.provider_label,
            ungrounded_figures=list(r.ungrounded_figures), unavailable_servers=dict(r.unavailable_servers),
            estimated_cost_usd=r.estimated_cost_usd, model_turns=r.model_turns, tool_calls=r.tool_calls,
            input_tokens=r.input_tokens, output_tokens=r.output_tokens,
            quotes=[QuoteRef(**q.__dict__) for q in stored.quotes],
            steps=[StepView(**s.__dict__) for s in stored.steps],
        )  # fmt: skip
