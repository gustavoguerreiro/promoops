"""Spec 4b: canonical approval payload, digest, draft lines and quote recomputation by replay (no I/O)."""

import copy
import uuid
from decimal import Decimal
from typing import Any

import pytest

from promoops.logistics.calendar import BusinessCalendar
from promoops.purchasing.domain import (
    approval_payload,
    canonical_json,
    draft_content,
    new_client_reference,
    payload_digest,
)
from promoops.quoting.replay import QuoteIntegrityError, verify_quote
from promoops.quoting.schemas import FulfillmentQuoteRequest, FulfillmentQuoteResult
from promoops.quoting.service import FulfillmentQuoteWorkflow
from tests.agent_fakes import NOW, FakeInvoker, MemoryQuoteStore

REQ = FulfillmentQuoteRequest(sku="WB-100-BLUE", quantity=2000, decoration_method_code="SP",
                              destination_postal_code="33101", required_business_days=10)  # fmt: skip


async def issued() -> tuple[FulfillmentQuoteResult, list[dict[str, Any]]]:
    store = MemoryQuoteStore()
    await FulfillmentQuoteWorkflow(
        FakeInvoker(), store, calendar=BusinessCalendar(), clock=lambda: NOW
    ).prepare(REQ)
    quote, evidence, _ = store.saved[0]
    return quote, evidence


def test_client_reference_format() -> None:
    refs = {new_client_reference() for _ in range(200)}
    assert len(refs) == 200 and all(r.startswith("PRO-") and len(r) == 14 for r in refs)


async def test_draft_lines_reproduce_the_quote_total() -> None:
    quote, _ = await issued()
    content = draft_content(quote)
    kinds = [line["kind"] for line in content["lines"]]
    assert kinds == ["MERCHANDISE", "SETUP", "RUN_CHARGES", "FREIGHT", "FREIGHT"]
    assert (
        sum(Decimal(line["amount"]) for line in content["lines"]) == quote.grand_total == Decimal("11022.00")
    )


async def test_digest_is_canonical_and_binds_every_field() -> None:
    quote, _ = await issued()
    args: dict[str, Any] = {"draft_id": uuid.UUID(int=1), "quote_id": uuid.UUID(int=2), "client_reference": "PRO-ABCDEFGHIJ",
                            "requester": "user:rita", "customer_number": "C1001", "customer_name": "BLUE HARBOR MARKETING",
                            "amount": Decimal("11022.00"), "currency": "USD", "content": draft_content(quote)}  # fmt: skip
    base = approval_payload(**args)
    assert payload_digest(base) == payload_digest(dict(reversed(list(base.items()))))  # key order irrelevant
    assert ", " not in canonical_json(base) and ": " not in canonical_json(base)  # compact separators
    assert base["schema"] == "promoops.po-approval.v1"
    for field, value in (
        ("amount", Decimal("11022.01")),
        ("customer_number", "C1002"),
        ("requester", "user:sam"),
    ):
        assert payload_digest(approval_payload(**{**args, field: value})) != payload_digest(base)
    tampered = copy.deepcopy(base)
    tampered["content"]["lines"][3]["amount"] = "1.00"
    assert payload_digest(tampered) != payload_digest(base)


async def test_replay_verifies_an_untouched_quote() -> None:
    quote, evidence = await issued()
    verified = await verify_quote(quote.model_dump(mode="json"), evidence, stored_digest=quote.evidence_sha256,
                                  calendar=BusinessCalendar())  # fmt: skip
    assert verified.grand_total == quote.grand_total


def _mutate_result(evidence: list[dict[str, Any]]) -> None:
    evidence[3]["result"]["quotes"][0]["amount"] = "1.00"  # cheaper freight, digest unchanged


@pytest.mark.parametrize("tamper", [
    lambda q, e: q.__setitem__("grand_total", "1.00"),
    lambda q, e: q.__setitem__("verdict", "FEASIBLE") or q.__setitem__("reasons", ["NO_SCHEDULE_SLACK"]),
    lambda q, e: q["shipments"][0].__setitem__("freight_amount", "1.00"),
    lambda q, e: _mutate_result(e),
    lambda q, e: e.append(copy.deepcopy(e[-1])),
    lambda q, e: e.reverse(),
    lambda q, e: q.__setitem__("expires_at", "2027-01-01T00:00:00Z"),
])  # fmt: skip
async def test_replay_detects_tampering(tamper: Any) -> None:
    quote, evidence = await issued()
    payload, ev = quote.model_dump(mode="json"), copy.deepcopy(evidence)
    tamper(payload, ev)
    with pytest.raises(QuoteIntegrityError):
        await verify_quote(payload, ev, stored_digest=quote.evidence_sha256, calendar=BusinessCalendar())


async def test_replay_fails_closed_when_the_rules_changed() -> None:
    """A holiday added after issue changes the deadline: old quotes must not silently pass."""
    from datetime import date

    quote, evidence = await issued()
    with pytest.raises(QuoteIntegrityError):
        await verify_quote(quote.model_dump(mode="json"), evidence, stored_digest=quote.evidence_sha256,
                           calendar=BusinessCalendar.with_holidays([date(2026, 12, 15)]))  # fmt: skip
