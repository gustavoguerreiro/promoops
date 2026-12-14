"""Agent orchestrator (spec 3, FR-3-2): a manual tool-use loop with budgets, an allowlist and an audit trail.

The model chooses tools and explains results. Code owns everything else: which tools exist, their inputs'
validation, the figures (quote workflow), the budgets, and the record of what happened.
"""

import asyncio
import contextlib
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal, Protocol
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from promoops import telemetry
from promoops.agent.budget import BudgetExceededError, BudgetTracker, RunBudget
from promoops.agent.grounding import trusted_figures, ungrounded_figures
from promoops.agent.pricing import PRICING_VERSION, estimate_cost
from promoops.agent.prompts import SYSTEM_PROMPT, WORKFLOW_TOOL_NAME, run_context, workflow_tool_spec
from promoops.agent.providers.base import LLMProvider, ProviderError
from promoops.agent.types import ModelTurn, ToolCall, ToolOutcome, ToolResult, ToolSpec, UsageEntry
from promoops.errors import DomainError
from promoops.logistics.calendar import BusinessCalendar
from promoops.logistics.holidays import DEFAULT_BUSINESS_HOLIDAYS
from promoops.quoting.schemas import FulfillmentQuoteRequest, FulfillmentQuoteResult
from promoops.quoting.service import FulfillmentQuoteWorkflow, QuoteDependencyError, QuoteStore

logger = logging.getLogger(__name__)

RunStatus = Literal[
    "completed",
    "budget_exceeded",
    "refused",
    "truncated",
    "timeout",
    "provider_error",
    "unsupported",
    "failed",
]
StepKind = Literal["model_turn", "tool_call", "workflow_step"]
MAX_QUESTION_CHARS = 2000
MAX_ARGUMENT_BYTES = 4096
MAX_PARALLEL_TOOLS = 4
# The scripted provider marks questions outside its scenarios with this raw stop reason.
SCRIPTED_UNSUPPORTED = "scripted_unsupported"


class Toolbox(Protocol):
    @property
    def unavailable_servers(self) -> dict[str, str]: ...

    def tool_specs(self) -> list[ToolSpec]: ...

    async def call_model_tool(self, name: str, arguments: Mapping[str, Any]) -> ToolOutcome: ...

    async def invoke(self, server: str, tool: str, arguments: Mapping[str, Any]) -> ToolOutcome: ...


ToolboxFactory = Callable[[str], AbstractAsyncContextManager[Toolbox]]


@dataclass(frozen=True)
class StepRecord:
    seq: int
    kind: StepKind
    name: str
    outcome: str  # success | tool_error | rejected | end_turn | tool_use | max_tokens | refusal | other
    error_code: str | None = None
    duration_ms: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    arguments: Mapping[str, Any] = field(default_factory=dict)


@dataclass
class AgentRunResult:
    run_id: uuid.UUID
    question: str
    status: RunStatus
    answer: str
    mode: str
    model: str
    provider_label: str
    started_at: datetime
    finished_at: datetime | None = None
    stop_reason: str = ""
    error_code: str | None = None
    model_turns: int = 0
    tool_calls: int = 0
    usage: list[UsageEntry] = field(default_factory=list)
    estimated_cost_usd: Decimal = Decimal(0)
    cost_includes_unpriced_model: bool = False
    pricing_version: str = PRICING_VERSION
    ungrounded_figures: list[str] = field(default_factory=list)
    quotes: list[FulfillmentQuoteResult] = field(default_factory=list)
    unavailable_servers: dict[str, str] = field(default_factory=dict)
    steps: list[StepRecord] = field(default_factory=list)

    def token_totals(self) -> dict[str, int]:
        return {
            "input_tokens": sum(u.input_tokens for u in self.usage),
            "output_tokens": sum(u.output_tokens for u in self.usage),
            "cache_creation_input_tokens": sum(u.cache_creation_input_tokens for u in self.usage),
            "cache_read_input_tokens": sum(u.cache_read_input_tokens for u in self.usage),
        }


class RunRecorder(Protocol):
    async def start(self, run: AgentRunResult, *, requested_by: str) -> None: ...

    async def step(self, run_id: uuid.UUID, step: StepRecord) -> None: ...

    async def finish(self, run: AgentRunResult) -> None: ...


class NullRecorder:
    async def start(self, run: AgentRunResult, *, requested_by: str) -> None:
        return None

    async def step(self, run_id: uuid.UUID, step: StepRecord) -> None:
        return None

    async def finish(self, run: AgentRunResult) -> None:
        return None


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _bounded_arguments(arguments: Mapping[str, Any]) -> Mapping[str, Any]:
    text = json.dumps(arguments, default=str)
    return arguments if len(text) <= MAX_ARGUMENT_BYTES else {"__truncated__": True, "bytes": len(text)}


def _validation_summary(exc: ValidationError) -> str:
    # Field locations and messages only: never echo the (model-chosen) input back verbatim.
    parts = [f"{'.'.join(str(p) for p in e['loc']) or 'input'}: {e['msg']}" for e in exc.errors()[:5]]
    return "Invalid input. " + "; ".join(parts)


class _RecordingInvoker:
    """Wraps the toolbox for the quote workflow: its internal MCP calls are recorded as steps, and their
    results join the grounding evidence (they are trusted MCP outputs too)."""

    def __init__(
        self,
        toolbox: Toolbox,
        record: Callable[[StepRecord], Awaitable[None]],
        next_seq: Callable[[], int],
        evidence: list[Mapping[str, Any]],
    ) -> None:
        self._toolbox, self._record, self._next_seq, self._evidence = toolbox, record, next_seq, evidence

    async def invoke(self, server: str, tool: str, arguments: Mapping[str, Any]) -> ToolOutcome:
        outcome = await self._toolbox.invoke(server, tool, arguments)
        await self._record(
            StepRecord(
                seq=self._next_seq(),
                kind="workflow_step",
                name=f"{server}.{tool}",
                outcome="success" if outcome.ok else "tool_error",
                error_code=outcome.error_code,
                duration_ms=outcome.duration_ms,
                arguments=_bounded_arguments(arguments),
            )
        )
        if outcome.ok and outcome.data is not None:
            self._evidence.append(outcome.data)
        return outcome


class AgentOrchestrator:
    def __init__(
        self,
        provider: LLMProvider,
        toolbox_factory: ToolboxFactory,
        quote_store: QuoteStore,
        *,
        budget: RunBudget | None = None,
        recorder: RunRecorder | None = None,
        calendar: BusinessCalendar | None = None,
        business_time_zone: str = "America/New_York",
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._provider = provider
        self._toolbox_factory = toolbox_factory
        self._quote_store = quote_store
        self._budget = budget or RunBudget()
        self._recorder = recorder or NullRecorder()
        # Default: the company calendar shared with logistics-mcp (review R3-03).
        self._calendar = calendar or BusinessCalendar.with_holidays(DEFAULT_BUSINESS_HOLIDAYS)
        self._tz_name = business_time_zone
        self._clock = clock

    async def run(self, question: str, *, requested_by: str = "cli") -> AgentRunResult:
        question = question.strip()
        if not 1 <= len(question) <= MAX_QUESTION_CHARS:
            raise ValueError(f"The question must be 1 to {MAX_QUESTION_CHARS} characters.")
        run = AgentRunResult(
            run_id=uuid.uuid4(),
            question=question,
            status="failed",
            answer="",
            mode=self._provider.mode,
            model=self._provider.model,
            provider_label=self._provider.label,
            started_at=self._clock(),
        )
        await self._recorder.start(run, requested_by=requested_by)
        logger.info("agent_run_started", extra={"run_id": str(run.run_id), "mode": run.mode})
        try:
            with telemetry.span("agent.run", mode=run.mode, model=run.model):
                async with asyncio.timeout(self._budget.timeout_seconds):
                    await self._loop(run)
        except TimeoutError:
            run.status, run.error_code = "timeout", "RUN_TIMEOUT"
            run.answer = self._cut_short(
                run, f"the {self._budget.timeout_seconds:g} s time limit was reached"
            )
        except ProviderError as exc:
            run.status, run.error_code = "provider_error", exc.code
            run.answer = self._cut_short(run, f"the language model provider failed ({exc.code})")
        except asyncio.CancelledError:
            # The caller went away or the process is shutting down: record the run as ended before the
            # cancellation propagates, so it does not stay "running" forever (review R7A-07).
            run.status, run.error_code = "failed", "CANCELLED"
            run.answer = self._cut_short(run, "the run was cancelled")
            run.finished_at = self._clock()
            with contextlib.suppress(Exception):
                await asyncio.shield(self._recorder.finish(run))
            raise
        except Exception:
            logger.exception("agent_run_failed", extra={"run_id": str(run.run_id)})
            run.status, run.error_code = "failed", "INTERNAL_ERROR"
            run.answer = self._cut_short(run, "an internal error occurred")
        run.finished_at = self._clock()
        cost = estimate_cost(run.usage)
        run.estimated_cost_usd, run.cost_includes_unpriced_model = cost.usd, cost.includes_unpriced_model
        totals = run.token_totals()
        telemetry.record_agent_run(
            mode=run.mode,
            model=run.model,
            status=run.status,
            input_tokens=totals["input_tokens"] + totals["cache_creation_input_tokens"],
            output_tokens=totals["output_tokens"],
            cache_read_tokens=totals["cache_read_input_tokens"],
            cost_usd=run.estimated_cost_usd,
        )
        try:
            await self._recorder.finish(run)
        except Exception:  # noqa: BLE001 - the answer is still returned; the failure is logged (review R3-07)
            logger.error("agent_run_record_failed", extra={"run_id": str(run.run_id), "stage": "finish"})
        logger.info(
            "agent_run_finished",
            extra={"run_id": str(run.run_id), "status": run.status, "turns": run.model_turns,
                   "tool_calls": run.tool_calls, "cost_usd": str(run.estimated_cost_usd)},
        )  # fmt: skip
        return run

    @staticmethod
    def _cut_short(run: AgentRunResult, why: str) -> str:
        partial = f"\n\nPartial answer before stopping:\n{run.answer}" if run.answer else ""
        return (
            f"The assistant stopped before finishing: {why}. No figures below should be relied on.{partial}"
        )

    async def _loop(self, run: AgentRunResult) -> None:
        tracker = BudgetTracker(self._budget)
        seq = 0

        def next_seq() -> int:
            nonlocal seq
            seq += 1
            return seq

        async def record(step: StepRecord) -> None:
            run.steps.append(step)
            logger.info(
                "agent_step",
                extra={"run_id": str(run.run_id), "seq": step.seq, "kind": step.kind,
                       "step_name": step.name, "outcome": step.outcome, "error_code": step.error_code,
                       "duration_ms": step.duration_ms},
            )  # fmt: skip
            try:
                await self._recorder.step(run.run_id, step)
            except Exception:  # noqa: BLE001 - fail open like read-tool auditing; logged (review R3-07)
                logger.error("agent_run_record_failed", extra={"run_id": str(run.run_id), "stage": "step"})

        evidence: list[Mapping[str, Any]] = []
        business_date = self._clock().astimezone(ZoneInfo(self._tz_name)).date().isoformat()

        async with self._toolbox_factory(str(run.run_id)) as toolbox:
            run.unavailable_servers = toolbox.unavailable_servers
            workflow = FulfillmentQuoteWorkflow(
                _RecordingInvoker(toolbox, record, next_seq, evidence),
                self._quote_store,
                calendar=self._calendar,
                business_time_zone=self._tz_name,
                clock=self._clock,
            )
            tools = [*toolbox.tool_specs(), workflow_tool_spec()]
            session = self._provider.open_session(system=SYSTEM_PROMPT, tools=tools)
            context = run_context(business_date=business_date, unavailable=run.unavailable_servers)
            turn: ModelTurn | None = None
            pending: Sequence[ToolResult] | None = None
            try:
                while True:
                    tracker.before_model_turn()
                    max_out = self._budget.max_output_tokens_per_turn
                    started = time.perf_counter()
                    with telemetry.span("agent.model_turn", turn=tracker.model_turns + 1):
                        if pending is None:
                            turn = await session.send_user_text(
                                f"{run.question}\n\n{context}", max_output_tokens=max_out
                            )
                        else:
                            turn = await session.send_tool_results(pending, max_output_tokens=max_out)
                    tracker.record_model_turn(turn.usage)
                    run.model_turns, run.usage = tracker.model_turns, list(tracker.usage)
                    if turn.text:
                        run.answer = turn.text
                    await record(
                        StepRecord(
                            seq=next_seq(),
                            kind="model_turn",
                            name=turn.served_by or run.model,
                            outcome=turn.stop,
                            duration_ms=int((time.perf_counter() - started) * 1000),
                            input_tokens=sum(u.input_tokens + u.cache_read_input_tokens
                                             + u.cache_creation_input_tokens for u in turn.usage),
                            output_tokens=sum(u.output_tokens for u in turn.usage),
                        )
                    )  # fmt: skip
                    run.stop_reason = turn.raw_stop_reason
                    if turn.stop == "tool_use" and turn.tool_calls:
                        # Before any tool runs (review R3-01): a turn that exhausted the budget gets no
                        # tools, because their results could never be reported (and a quote would persist).
                        tracker.before_tools(len(turn.tool_calls))
                        run.tool_calls = tracker.tool_calls
                        pending = await self._execute(
                            turn.tool_calls, toolbox, workflow, run, evidence, record, next_seq
                        )
                        continue
                    break
            except BudgetExceededError as exc:
                run.status, run.error_code = "budget_exceeded", f"BUDGET_{exc.limit.upper()}"
                run.answer = self._cut_short(run, f"the run budget '{exc.limit}' was reached")
                return

        assert turn is not None  # the loop always produces at least one turn
        self._finish_from_turn(run, turn, evidence, business_date)

    def _finish_from_turn(
        self, run: AgentRunResult, turn: ModelTurn, evidence: list[Mapping[str, Any]], business_date: str
    ) -> None:
        if turn.stop == "end_turn":
            run.status = "unsupported" if turn.raw_stop_reason == SCRIPTED_UNSUPPORTED else "completed"
            run.answer = turn.text
            trusted = trusted_figures(evidence, run.question, business_date)
            run.ungrounded_figures = ungrounded_figures(run.answer, trusted)
        elif turn.stop == "max_tokens":
            run.status, run.error_code = "truncated", "LLM_MAX_TOKENS"
            run.answer = self._cut_short(run, "the model reached its output limit")
        elif turn.stop == "refusal":
            run.status, run.error_code = "refused", "LLM_REFUSAL"
            run.answer = "The language model declined to answer this request."
        else:
            run.status, run.error_code = "provider_error", "LLM_UNEXPECTED_STOP"
            run.answer = self._cut_short(
                run, f"the model stopped unexpectedly ({turn.raw_stop_reason or 'unknown'})"
            )

    async def _execute(
        self,
        calls: Sequence[ToolCall],
        toolbox: Toolbox,
        workflow: FulfillmentQuoteWorkflow,
        run: AgentRunResult,
        evidence: list[Mapping[str, Any]],
        record: Callable[[StepRecord], Awaitable[None]],
        next_seq: Callable[[], int],
    ) -> list[ToolResult]:
        semaphore = asyncio.Semaphore(MAX_PARALLEL_TOOLS)

        async def one(call: ToolCall) -> tuple[ToolCall, ToolOutcome]:
            async with semaphore:
                try:
                    return call, await self._dispatch(call, toolbox, workflow, run)
                except Exception:
                    logger.exception(
                        "agent_tool_failed", extra={"run_id": str(run.run_id), "tool": call.name[:64]}
                    )
                    return call, ToolOutcome(
                        ok=False, error_code="INTERNAL_ERROR", message="The tool failed."
                    )

        outcomes = await asyncio.gather(*(one(c) for c in calls))
        results: list[ToolResult] = []
        for call, outcome in outcomes:  # gather keeps call order: results go back in that order
            known = call.name == WORKFLOW_TOOL_NAME or outcome.error_code != "UNKNOWN_TOOL"
            await record(
                StepRecord(
                    seq=next_seq(),
                    kind="tool_call",
                    name=call.name if known else "<unknown>",
                    outcome="success" if outcome.ok else ("rejected" if not known else "tool_error"),
                    error_code=outcome.error_code,
                    duration_ms=outcome.duration_ms,
                    arguments=_bounded_arguments(call.arguments)
                    if known
                    else {"requested_name": call.name[:64]},
                )
            )
            if outcome.ok and outcome.data is not None:
                evidence.append(outcome.data)
                results.append(ToolResult(call.id, json.dumps(outcome.data, default=str, ensure_ascii=False)))
            else:
                body = {"error_code": outcome.error_code, "message": outcome.message}
                results.append(ToolResult(call.id, json.dumps(body, ensure_ascii=False), is_error=True))
        return results

    async def _dispatch(
        self, call: ToolCall, toolbox: Toolbox, workflow: FulfillmentQuoteWorkflow, run: AgentRunResult
    ) -> ToolOutcome:
        if call.name != WORKFLOW_TOOL_NAME:
            return await toolbox.call_model_tool(call.name, call.arguments)
        started = time.perf_counter()

        def ms() -> int:
            return int((time.perf_counter() - started) * 1000)

        try:
            request = FulfillmentQuoteRequest.model_validate(dict(call.arguments))
        except ValidationError as exc:
            return ToolOutcome(ok=False, error_code="INVALID_ARGUMENT", message=_validation_summary(exc))
        try:
            quote = await workflow.prepare(request, run_id=run.run_id)
        except QuoteDependencyError as exc:
            return ToolOutcome(ok=False, error_code=exc.code, message=exc.message, duration_ms=ms())
        except DomainError as exc:
            return ToolOutcome(ok=False, error_code=exc.code, message=exc.message, duration_ms=ms())
        run.quotes.append(quote)
        return ToolOutcome(ok=True, data=quote.model_dump(mode="json"), server="quoting",
                           tool="prepare_fulfillment_quote", duration_ms=ms())  # fmt: skip
