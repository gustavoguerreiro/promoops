"""Versioned LLM pricing table and cost estimation (spec 3, FR-3-8). Pure.

Every figure produced here is an *estimate*: the provider's invoice is authoritative. Rates are USD per
million tokens. Source: the Claude API model table cached 2026-11-03 (input/output; cache reads where
published). Where a cache rate is not published in that table, the standard multipliers are used
(5-minute cache write = 1.25 x input, cache read = 0.1 x input) and the row says so.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from promoops.agent.types import UsageEntry

PRICING_VERSION = "anthropic-2026-11-03"
PRICING_EFFECTIVE_DATE = date(2026, 11, 3)
_MTOK = Decimal(1_000_000)
_D = Decimal


@dataclass(frozen=True)
class ModelRates:
    input: Decimal
    output: Decimal
    cache_write: Decimal
    cache_read: Decimal
    cache_rates_published: bool


def _standard(input_rate: str, output_rate: str) -> ModelRates:
    i = _D(input_rate)
    return ModelRates(i, _D(output_rate), i * _D("1.25"), i * _D("0.1"), cache_rates_published=False)


RATES: dict[str, ModelRates] = {
    # Rows with published cache-read rates (and, for Fable/Mythos 5.2, a published 5-minute write rate).
    "claude-opus-5-5": ModelRates(
        _D("4.00"), _D("20.00"), _D("5.00"), _D("0.20"), cache_rates_published=True
    ),
    "claude-sonnet-5-5": ModelRates(
        _D("2.00"), _D("10.00"), _D("2.50"), _D("0.10"), cache_rates_published=True
    ),
    "claude-fable-5-2": ModelRates(
        _D("8.00"), _D("40.00"), _D("10.00"), _D("0.20"), cache_rates_published=True
    ),
    "claude-mythos-5-2": ModelRates(
        _D("8.00"), _D("40.00"), _D("10.00"), _D("0.20"), cache_rates_published=True
    ),
    "claude-fable-5-1": ModelRates(
        _D("10.00"), _D("50.00"), _D("12.50"), _D("0.25"), cache_rates_published=True
    ),
    "claude-mythos-5-1": ModelRates(
        _D("10.00"), _D("50.00"), _D("12.50"), _D("0.25"), cache_rates_published=True
    ),
    "claude-fable-5": ModelRates(
        _D("10.00"), _D("50.00"), _D("12.50"), _D("1.00"), cache_rates_published=True
    ),
    # Standard multipliers for cache rates.
    "claude-opus-5": _standard("5.00", "25.00"),
    "claude-opus-4-8": _standard("5.00", "25.00"),
    "claude-opus-4-7": _standard("5.00", "25.00"),
    "claude-opus-4-6": _standard("5.00", "25.00"),
    "claude-sonnet-5": _standard("2.00", "10.00"),
    "claude-sonnet-4-6": _standard("3.00", "15.00"),
    "claude-haiku-5-5": _standard("0.10", "0.50"),
    "claude-haiku-4-5": _standard("1.00", "5.00"),
}

# An unpriced model (e.g. a fallback we did not anticipate) is charged at the most expensive rate in the
# table, which covers every current model (review R3-02), so the cost budget errs on the side of stopping.
_CONSERVATIVE = ModelRates(
    max(r.input for r in RATES.values()),
    max(r.output for r in RATES.values()),
    max(r.cache_write for r in RATES.values()),
    max(r.cache_read for r in RATES.values()),
    cache_rates_published=False,
)


@dataclass(frozen=True)
class CostEstimate:
    usd: Decimal
    includes_unpriced_model: bool
    pricing_version: str = PRICING_VERSION


def rates_for(model: str) -> ModelRates | None:
    return RATES.get(model)


def entry_cost(entry: UsageEntry) -> tuple[Decimal, bool]:
    """Exact (unrounded) cost of one usage entry, and whether a conservative rate was used."""
    rates = rates_for(entry.model)
    unpriced = rates is None
    r = rates or _CONSERVATIVE
    cost = (
        _D(entry.input_tokens) * r.input
        + _D(entry.output_tokens) * r.output
        + _D(entry.cache_creation_input_tokens) * r.cache_write
        + _D(entry.cache_read_input_tokens) * r.cache_read
    ) / _MTOK
    return cost, unpriced


def estimate_cost(entries: Iterable[UsageEntry]) -> CostEstimate:
    total, unpriced = _D(0), False
    for entry in entries:
        cost, was_unpriced = entry_cost(entry)
        total += cost
        unpriced = unpriced or was_unpriced
    # NUMERIC(12,6) in agent_runs: micro-dollar precision is plenty for an estimate.
    return CostEstimate(total.quantize(_D("0.000001"), rounding=ROUND_HALF_UP), unpriced)
