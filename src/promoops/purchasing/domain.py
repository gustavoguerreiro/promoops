"""Purchase-order drafts and approval payloads (spec 4b). Pure: no I/O.

Every figure comes from a verified quote; the model supplies only a quote ID and a customer number.
"""

import base64
import hashlib
import json
import secrets
import uuid
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from promoops.errors import DomainError
from promoops.quoting.replay import QuoteIntegrityError
from promoops.quoting.schemas import FulfillmentQuoteResult

PAYLOAD_SCHEMA = "promoops.po-approval.v1"


class PurchasingError(DomainError):
    code = "PURCHASING_ERROR"


class QuoteNotFoundError(PurchasingError):
    code = "QUOTE_NOT_FOUND"


class CustomerNotAssignedError(PurchasingError):
    code = "CUSTOMER_NOT_ASSIGNED"


class QuoteNotActionableError(PurchasingError):
    code = "QUOTE_NOT_ACTIONABLE"


class QuoteExpiredError(PurchasingError):
    code = "QUOTE_EXPIRED"


class DraftExistsError(PurchasingError):
    code = "DRAFT_EXISTS"


class DraftNotFoundError(PurchasingError):
    code = "DRAFT_NOT_FOUND"


class DraftNotSubmittableError(PurchasingError):
    code = "DRAFT_NOT_SUBMITTABLE"


class ApprovalNotFoundError(PurchasingError):
    code = "NOT_FOUND"


class SelfApprovalError(PurchasingError):
    code = "SELF_APPROVAL_FORBIDDEN"


class ApprovalNotPendingError(PurchasingError):
    code = "APPROVAL_NOT_PENDING"


class ApprovalExpiredError(PurchasingError):
    code = "APPROVAL_EXPIRED"


class DigestMismatchError(PurchasingError):
    code = "DIGEST_MISMATCH"


class ApprovalIntegrityError(PurchasingError):
    """The stored approval payload no longer matches its digest or its draft (review R4b-04)."""

    code = "APPROVAL_INTEGRITY_ERROR"
    audit_outcome = "upstream_error"


def new_client_reference() -> str:
    """`PRO-` + 10 base32 characters: our idempotency key towards the ERP (spec 4b, FR-4b-2; used in 4c)."""
    return "PRO-" + base64.b32encode(secrets.token_bytes(10)).decode("ascii")[:10]


def _amount(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.01")), "f")


def draft_lines(quote: FulfillmentQuoteResult) -> list[dict[str, Any]]:
    p = quote.pricing
    lines: list[dict[str, Any]] = [
        {
            "kind": "MERCHANDISE",
            "sku": quote.sku,
            "quantity": quote.quantity,
            "unit_price": format(p.unit_price, "f"),
            "amount": _amount(p.product_subtotal),
        },
        {
            "kind": "SETUP",
            "decoration_method_code": quote.decoration_method_code,
            "amount": _amount(p.setup_total),
        },
        {
            "kind": "RUN_CHARGES",
            "decoration_method_code": quote.decoration_method_code,
            "amount": _amount(p.run_charge_total),
        },
    ]
    lines += [
        {
            "kind": "FREIGHT",
            "origin_warehouse_code": s.origin_warehouse_code,
            "service_level": s.service_level,
            "cartons": s.cartons,
            "quantity": s.quantity,
            "amount": _amount(s.freight_amount),
        }
        for s in quote.shipments
    ]
    total = sum((Decimal(line["amount"]) for line in lines), Decimal(0))
    if quote.grand_total is None or total != quote.grand_total:
        # The lines must reproduce the verified total exactly; anything else is an integrity failure.
        raise QuoteIntegrityError("The quote's lines do not add up to its total.")
    return lines


def draft_content(quote: FulfillmentQuoteResult) -> dict[str, Any]:
    return {
        "lines": draft_lines(quote),
        "sku": quote.sku,
        "product_code": quote.product_code,
        "quantity": quote.quantity,
        "destination_postal_code": quote.destination_postal_code,
        "ship_date": quote.ship_date.isoformat(),
        "deadline_date": quote.deadline_date.isoformat(),
        "quote_evidence_sha256": quote.evidence_sha256,
        "quote_expires_at": quote.expires_at.isoformat() if quote.expires_at else None,
    }


def approval_payload(
    *,
    draft_id: uuid.UUID,
    quote_id: uuid.UUID,
    client_reference: str,
    requester: str,
    customer_number: str,
    customer_name: str,
    amount: Decimal,
    currency: str,
    content: Mapping[str, Any],
) -> dict[str, Any]:
    """The exact document a manager approves. Versioned so a future change cannot reinterpret old digests."""
    return {
        "schema": PAYLOAD_SCHEMA,
        "draft_id": str(draft_id),
        "quote_id": str(quote_id),
        "client_reference": client_reference,
        "requester": requester,
        "customer_number": customer_number,
        "customer_name": customer_name,
        "amount": _amount(amount),
        "currency": currency,
        # Nested, so no content key can ever override a bound top-level field (review R4b-09).
        "content": dict(content),
    }


def canonical_json(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def payload_digest(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json(payload).encode("ascii")).hexdigest()
