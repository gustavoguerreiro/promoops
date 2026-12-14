"""Recompute a stored quote from its stored evidence (spec 4b, FR-4b-1(d); review R3-12).

The evidence is replayed through the *same* workflow code that produced the quote: a replay invoker serves
each recorded tool result in order, and refuses any call that differs from the recorded one. The result
must match the stored quote field by field. A mismatch means the stored row, its evidence, or the rules
changed since issue; all three fail closed with QUOTE_INTEGRITY_ERROR.
"""

import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from promoops.errors import DomainError
from promoops.logistics.calendar import BusinessCalendar
from promoops.quoting.domain import evidence_digest
from promoops.quoting.schemas import FulfillmentQuoteRequest, FulfillmentQuoteResult
from promoops.quoting.service import FulfillmentQuoteWorkflow
from promoops.tool_outcome import ToolOutcome

# Fields that are expected to differ between the original and the replay.
_VOLATILE = frozenset({"quote_id"})


class QuoteIntegrityError(DomainError):
    code = "QUOTE_INTEGRITY_ERROR"
    audit_outcome = "upstream_error"


class _ReplayInvoker:
    def __init__(self, evidence: Sequence[Mapping[str, Any]]) -> None:
        self._items = list(evidence)
        self._next = 0

    async def invoke(self, server: str, tool: str, arguments: Mapping[str, Any]) -> ToolOutcome:
        if self._next >= len(self._items):
            raise QuoteIntegrityError("The stored evidence is shorter than the quote workflow requires.")
        item = self._items[self._next]
        self._next += 1
        if item.get("tool") != f"{server}.{tool}" or dict(item.get("arguments", {})) != dict(arguments):
            raise QuoteIntegrityError("The stored evidence does not match the calls the workflow makes.")
        result = item.get("result")
        if not isinstance(result, dict):
            raise QuoteIntegrityError("The stored evidence has an invalid result.")
        return ToolOutcome(ok=True, data=result, server=server, tool=tool)

    @property
    def exhausted(self) -> bool:
        return self._next == len(self._items)


class _DiscardStore:
    async def save(
        self, quote: FulfillmentQuoteResult, *, evidence: list[dict[str, Any]], run_id: uuid.UUID | None
    ) -> None:
        return None


async def verify_quote(
    payload: Mapping[str, Any],
    evidence: Sequence[Mapping[str, Any]],
    *,
    stored_digest: str,
    calendar: BusinessCalendar,
    business_time_zone: str = "America/New_York",
) -> FulfillmentQuoteResult:
    """Return the stored quote, validated, if and only if replaying its evidence reproduces it."""
    try:
        stored = FulfillmentQuoteResult.model_validate(payload)
    except ValueError as exc:
        raise QuoteIntegrityError("The stored quote is not a valid quote document.") from exc
    request = FulfillmentQuoteRequest(
        sku=stored.sku,
        quantity=stored.quantity,
        decoration_method_code=stored.decoration_method_code,
        imprint_colors=stored.imprint_colors,
        locations=stored.locations,
        destination_postal_code=stored.destination_postal_code,
        required_business_days=stored.required_business_days,
    )
    if (
        evidence_digest(request, evidence, stored.business_date) != stored_digest
        or stored.evidence_sha256 != stored_digest
    ):
        raise QuoteIntegrityError("The stored evidence does not match the quote's digest.")
    computed_at: datetime = stored.computed_at
    invoker = _ReplayInvoker(evidence)
    workflow = FulfillmentQuoteWorkflow(
        invoker,
        _DiscardStore(),
        calendar=calendar,
        business_time_zone=business_time_zone,
        clock=lambda: computed_at,
    )
    try:
        replayed = await workflow.prepare(request)
    except QuoteIntegrityError:
        raise
    except DomainError as exc:
        raise QuoteIntegrityError(f"Replaying the quote failed: {exc.code}.") from exc
    if not invoker.exhausted:
        raise QuoteIntegrityError("The stored evidence contains calls the workflow does not make.")
    a = stored.model_dump(mode="json", exclude=set(_VOLATILE))
    b = replayed.model_dump(mode="json", exclude=set(_VOLATILE))
    if a != b:
        differing = sorted(k for k in a if a.get(k) != b.get(k))
        raise QuoteIntegrityError(
            f"The stored quote does not follow from its evidence ({', '.join(differing)})."
        )
    return stored
