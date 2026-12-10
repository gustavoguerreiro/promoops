"""Per-run budgets (spec 3, FR-3-7). Pure bookkeeping: checked before each model or tool call."""

from dataclasses import dataclass, field
from decimal import Decimal

from promoops.agent.pricing import estimate_cost
from promoops.agent.types import UsageEntry


@dataclass(frozen=True)
class RunBudget:
    max_model_turns: int = 8
    max_tool_calls: int = 24
    max_output_tokens_per_turn: int = 16_000
    max_total_tokens: int = 400_000
    max_cost_usd: Decimal = Decimal("1.00")
    timeout_seconds: float = 180.0

    def __post_init__(self) -> None:
        if not (
            1 <= self.max_model_turns <= 50
            and 1 <= self.max_tool_calls <= 200
            and 256 <= self.max_output_tokens_per_turn <= 21_000  # non-streaming SDK limit (R3-04)
            and 1_000 <= self.max_total_tokens <= 5_000_000
            and Decimal(0) < self.max_cost_usd <= Decimal(50)
            and 1 <= self.timeout_seconds <= 1800
        ):
            raise ValueError("run budget out of bounds")


class BudgetExceededError(Exception):
    def __init__(self, limit: str) -> None:
        super().__init__(f"Run budget exceeded: {limit}.")
        self.limit = limit


@dataclass
class BudgetTracker:
    budget: RunBudget
    model_turns: int = 0
    tool_calls: int = 0
    usage: list[UsageEntry] = field(default_factory=list)

    @property
    def total_tokens(self) -> int:
        return sum(
            u.input_tokens + u.output_tokens + u.cache_creation_input_tokens + u.cache_read_input_tokens
            for u in self.usage
        )

    @property
    def cost_usd(self) -> Decimal:
        return estimate_cost(self.usage).usd

    def before_model_turn(self) -> None:
        if self.model_turns >= self.budget.max_model_turns:
            raise BudgetExceededError("max_model_turns")
        self._check_spend()

    def record_model_turn(self, usage: tuple[UsageEntry, ...]) -> None:
        self.model_turns += 1
        self.usage.extend(usage)

    def before_tools(self, count: int) -> None:
        """Called after a model turn that requests tools, before any of them runs (review R3-01): the results
        need a further turn to be reported, and the spend so far must still be within budget."""
        if self.model_turns >= self.budget.max_model_turns:
            raise BudgetExceededError("max_model_turns")
        self._check_spend()
        self.reserve_tool_calls(count)

    def reserve_tool_calls(self, count: int) -> None:
        """All-or-nothing: a turn asking for more tools than remain runs none of them."""
        if self.tool_calls + count > self.budget.max_tool_calls:
            raise BudgetExceededError("max_tool_calls")
        self.tool_calls += count

    def _check_spend(self) -> None:
        if self.total_tokens >= self.budget.max_total_tokens:
            raise BudgetExceededError("max_total_tokens")
        if self.cost_usd >= self.budget.max_cost_usd:
            raise BudgetExceededError("max_cost_usd")
