"""Execution of approved purchase orders in the legacy ERP, and reconciliation (spec 4c, ADR-0005).

Invariants:
- the claim row is committed *before* the ERP is called, so a crash or a race can never send twice
  without a record;
- the order sent is derived from the *approved payload*, after re-checking that payload against its
  digest and against the current draft;
- an ambiguous ERP outcome is recorded as EXECUTION_UNCERTAIN and is never re-sent by the tool:
  reconciliation looks the order up by our client reference.

Exactly-once is not claimed: delivery is at-least-once, made idempotent by the ERP's client-reference key.
"""

import logging
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, Protocol

from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops.db.models import ApprovalRequest, PoExecution, PurchaseOrderDraft
from promoops.errors import DomainError
from promoops.integrations.legacy_erp import (
    ErpError,
    ErpOrderReference,
    ErpSubmitLine,
    ErpSubmitOrder,
    ErpSubmitResult,
)
from promoops.purchasing.domain import (
    ApprovalIntegrityError,
    PurchasingError,
    QuoteExpiredError,
    payload_digest,
)
from promoops.purchasing.service import PurchasingService

logger = logging.getLogger(__name__)

ExecutionStatus = Literal[
    "IN_PROGRESS", "SUBMITTED", "REJECTED", "EXECUTION_UNCERTAIN", "NOT_SENT", "NEEDS_ATTENTION"
]
STALE_IN_PROGRESS = timedelta(minutes=2)
NOT_FOUND_GRACE = timedelta(seconds=60)
# After this many sends that ended uncertain/not found, a person looks at it (review R4c-04).
MAX_ATTEMPTS = 3
MAX_ERP_LINES = 50
MAX_ERP_QUANTITY = 1_000_000
MAX_ERP_AMOUNT = Decimal("100000000000")  # Money: 13 digits, 2 decimals


class ApprovalNotFoundForExecutionError(PurchasingError):
    code = "APPROVAL_NOT_FOUND"


class ApprovalNotApprovedError(PurchasingError):
    code = "APPROVAL_NOT_APPROVED"


class ExecutionExistsError(PurchasingError):
    code = "EXECUTION_EXISTS"


class IdempotencyKeyReusedError(PurchasingError):
    code = "IDEMPOTENCY_KEY_REUSED"


class ErpContractViolationError(PurchasingError):
    code = "ERP_CONTRACT_VIOLATION"


class ErpOrders(Protocol):
    async def submit_purchase_order(self, order: ErpSubmitOrder) -> ErpSubmitResult: ...

    async def find_order_by_client_reference(self, client_reference: str) -> ErpOrderReference | None: ...


class PurchaseOrderExecutionView(BaseModel):
    execution_id: uuid.UUID
    approval_id: uuid.UUID
    client_reference: str
    status: ExecutionStatus
    erp_purchase_order_number: str | None
    erp_factory_order_number: str | None
    amount: Decimal
    currency: str
    attempts: int
    last_error_code: str | None
    created_at: datetime
    updated_at: datetime
    message: str


_MESSAGES: dict[str, str] = {
    "IN_PROGRESS": "The order is being sent to the ERP.",
    "SUBMITTED": "The ERP accepted the order.",
    "REJECTED": "The ERP rejected the order; it was not created. Nothing will be retried automatically.",
    "EXECUTION_UNCERTAIN": (
        "The ERP did not confirm in time, so the order MAY exist. It will NOT be re-sent; reconciliation "
        "will look it up by its client reference. Do not submit it again."
    ),
    "NOT_SENT": "The order was not sent. Calling again retries safely, with the same or a new key.",
    "NEEDS_ATTENTION": "The ERP holds an order for this reference that differs from the approved one. "
    "A person must resolve it.",
}


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _view(e: PoExecution) -> PurchaseOrderExecutionView:
    return PurchaseOrderExecutionView(
        execution_id=e.id,
        approval_id=e.approval_id,
        client_reference=e.client_reference,
        status=e.status,
        erp_purchase_order_number=e.erp_purchase_order_number,
        erp_factory_order_number=e.erp_factory_order_number,
        amount=e.amount,
        currency=e.currency,
        attempts=e.attempts,
        last_error_code=e.last_error_code,
        created_at=e.created_at,
        updated_at=e.updated_at,
        message=_MESSAGES[e.status],
    )


def erp_order(payload: Mapping[str, Any]) -> ErpSubmitOrder:
    """The ERP order is derived only from the approved payload (spec 4c §4)."""
    content = payload["content"]
    lines: list[ErpSubmitLine] = []
    for line in content["lines"]:
        kind, amount = line["kind"], Decimal(line["amount"])
        if kind == "MERCHANDISE":
            lines.append(
                ErpSubmitLine(line["sku"], f"{line['sku']} decorated", int(line["quantity"]), amount)
            )
        elif kind in ("SETUP", "RUN_CHARGES"):
            code = "SETUP" if kind == "SETUP" else "RUN"
            lines.append(
                ErpSubmitLine(
                    f"{code}-{line['decoration_method_code']}", kind.replace("_", " ").lower(), 1, amount
                )
            )
        elif kind == "FREIGHT":
            # Quantity 1: the ERP stores unit prices with 4 decimals, so "9 cartons x 4.4444" would read back
            # as 39.9996. Charges go as one unit at their exact amount (found against the simulator, 4c).
            description = f"freight {line['service_level']} {line['cartons']} ctn"
            lines.append(ErpSubmitLine(f"FRT-{line['origin_warehouse_code']}", description, 1, amount))
        else:  # pragma: no cover - the payload schema only has these kinds
            raise ApprovalIntegrityError(f"Unknown line kind {kind}.")
    total = Decimal(payload["amount"])
    if sum((line.extended_amount for line in lines), Decimal(0)) != total:
        raise ApprovalIntegrityError("The approved lines do not add up to the approved amount.")
    # The ERP contract's bounds (WSDL): an order outside them would fault deterministically on every
    # attempt, so it is refused before any claim (review R4c-04).
    if not 1 <= len(lines) <= MAX_ERP_LINES or any(
        not 1 <= line.quantity <= MAX_ERP_QUANTITY for line in lines
    ):
        raise ErpContractViolationError("The order exceeds the ERP's line or quantity limits.")
    if total >= MAX_ERP_AMOUNT or any(line.extended_amount >= MAX_ERP_AMOUNT for line in lines):
        raise ErpContractViolationError("The order amount exceeds the ERP's limits.")
    return ErpSubmitOrder(
        client_reference=payload["client_reference"],
        customer_number=payload["customer_number"],
        currency=payload["currency"],
        requested_in_hands_date=date.fromisoformat(content["deadline_date"]),
        lines=tuple(lines),
        order_total=total,
    )


@dataclass(frozen=True)
class _Outcome:
    status: ExecutionStatus
    po_number: str | None = None
    factory_number: str | None = None
    error_code: str | None = None


def _classify(result: ErpSubmitResult, amount: Decimal) -> _Outcome:
    if result.outcome in ("ACCEPTED", "DUPLICATE"):
        if result.order_total != amount:
            # Keep the ERP's numbers: a person resolves it with them (review R4c-09).
            return _Outcome(
                "NEEDS_ATTENTION",
                result.purchase_order_number,
                result.factory_order_number,
                "ERP_TOTAL_MISMATCH",
            )
        return _Outcome(
            "SUBMITTED",
            result.purchase_order_number,
            result.factory_order_number,
            "ERP_DUPLICATE" if result.outcome == "DUPLICATE" else None,
        )
    if result.outcome == "REJECTED":
        return _Outcome("REJECTED", error_code=result.error_code)
    if result.outcome == "CONFLICT":
        # The reference exists in the ERP with other content: an order exists, so never "not created".
        return _Outcome(
            "NEEDS_ATTENTION", result.purchase_order_number, result.factory_order_number, result.error_code
        )
    if result.outcome == "NOT_SENT":
        return _Outcome("NOT_SENT", error_code=result.error_code)
    return _Outcome("EXECUTION_UNCERTAIN", error_code=result.error_code)


class ExecutionService:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        erp: ErpOrders,
        *,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._sessions = session_factory
        self._erp = erp
        self._clock = clock

    async def get(self, owner: str, approval_id: uuid.UUID) -> PurchaseOrderExecutionView:
        async with self._sessions() as session:
            row = (
                await session.execute(
                    select(PoExecution).where(
                        PoExecution.approval_id == approval_id, PoExecution.requester == owner
                    )
                )
            ).scalar_one_or_none()
        if row is None:
            raise ApprovalNotFoundForExecutionError("No execution for this approval among yours.")
        return _view(row)

    async def _preconditions(self, session: AsyncSession, approval: ApprovalRequest, now: datetime) -> None:
        if approval.status != "APPROVED":
            raise ApprovalNotApprovedError(f"The approval request is {approval.status}.")
        if not await PurchasingService._intact(session, approval):
            raise ApprovalIntegrityError("The approved payload no longer matches its draft or digest.")
        draft = await session.get(PurchaseOrderDraft, approval.draft_id)
        expiry = draft.content.get("quote_expires_at") if draft is not None else None
        if expiry is None or datetime.fromisoformat(expiry) <= now:
            raise QuoteExpiredError("The quote behind this approval has expired; prepare a new one.")

    @staticmethod
    async def _key_taken(session: AsyncSession, owner: str, key: str) -> bool:
        stmt = select(PoExecution.id).where(
            PoExecution.requester == owner, PoExecution.idempotency_key == key
        )
        return (await session.execute(stmt)).first() is not None

    async def _claim(
        self, owner: str, approval_id: uuid.UUID, key: str
    ) -> tuple[PoExecution, bool, dict[str, Any]]:
        """Returns (row, must_send, verified payload). Commits before returning, so the claim is durable
        before any send; the payload returned is the one verified in this transaction (review R4c-03)."""
        now = self._clock()
        async with self._sessions() as session, session.begin():
            approval = await session.get(ApprovalRequest, approval_id)
            if approval is None or approval.requester != owner:
                raise ApprovalNotFoundForExecutionError("No such approval among yours.")
            existing = (
                await session.execute(
                    select(PoExecution).where(PoExecution.approval_id == approval_id).with_for_update()
                )
            ).scalar_one_or_none()
            if existing is not None:
                if existing.status != "NOT_SENT":
                    if existing.idempotency_key != key:
                        raise ExecutionExistsError(
                            f"This approval was already executed ({existing.status}) with another key."
                        )
                    return existing, False, {}  # idempotent replay: report, never resend
                if existing.idempotency_key != key:
                    # NOT_SENT proves nothing reached the ERP, and the ERP dedupes on the client reference,
                    # so the same requester may retry under a new key: a caller that lost the original key
                    # (a later agent run) is not stuck for good (review R7A-02).
                    if await self._key_taken(session, owner, key):
                        raise IdempotencyKeyReusedError("This idempotency key belongs to another execution.")
                    existing.idempotency_key = key
                await self._preconditions(session, approval, now)
                payload = dict(approval.payload)
                erp_order(payload)  # contract bounds before re-claiming
                existing.status, existing.attempts, existing.updated_at = (
                    "IN_PROGRESS",
                    existing.attempts + 1,
                    now,
                )
                return existing, True, payload
            if await self._key_taken(session, owner, key):
                raise IdempotencyKeyReusedError("This idempotency key belongs to another execution.")
            await self._preconditions(session, approval, now)
            payload = dict(approval.payload)
            erp_order(payload)  # contract bounds before claiming (review R4c-04)
            row = PoExecution(
                id=uuid.uuid4(),
                approval_id=approval.id,
                draft_id=approval.draft_id,
                requester=owner,
                client_reference=approval.payload["client_reference"],
                idempotency_key=key,
                payload_digest=approval.payload_digest,
                # From the verified payload, which the digest covers (review R4c-03).
                amount=Decimal(payload["amount"]),
                currency=payload["currency"],
                status="IN_PROGRESS",
                attempts=1,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            return row, True, payload

    async def execute(
        self, owner: str, approval_id: uuid.UUID, idempotency_key: str
    ) -> PurchaseOrderExecutionView:
        try:
            row, must_send, payload = await self._claim(owner, approval_id, idempotency_key)
        except IntegrityError as exc:
            if "uq_po_executions_requester" in str(exc.orig):
                raise IdempotencyKeyReusedError(
                    "This idempotency key belongs to another execution."
                ) from None
            # A concurrent claim won the unique constraint: report its state instead of sending.
            async with self._sessions() as session:
                winner = (
                    await session.execute(select(PoExecution).where(PoExecution.approval_id == approval_id))
                ).scalar_one_or_none()
            if winner is None or winner.idempotency_key != idempotency_key:
                raise ExecutionExistsError("This approval is being executed with another key.") from None
            return _view(winner)
        if not must_send:
            return _view(row)
        if payload_digest(payload) != row.payload_digest:  # never send anything but the approved bytes
            raise ApprovalIntegrityError("The payload to send does not match the approved digest.")
        order = erp_order(payload)
        result = await self._erp.submit_purchase_order(order)
        outcome = _classify(result, row.amount)
        now = self._clock()
        async with self._sessions() as session, session.begin():
            updated = (
                await session.execute(
                    update(PoExecution)
                    .where(
                        PoExecution.id == row.id,
                        PoExecution.status == "IN_PROGRESS",
                        PoExecution.attempts == row.attempts,  # this attempt, not a later one (R4c-01)
                    )
                    .values(
                        status=outcome.status,
                        erp_purchase_order_number=outcome.po_number,
                        erp_factory_order_number=outcome.factory_number,
                        last_error_code=outcome.error_code,
                        updated_at=now,
                        submitted_at=now if outcome.status == "SUBMITTED" else None,
                    )
                    .returning(PoExecution)
                )
            ).scalar_one_or_none()
            if updated is None:
                logger.warning("po_execution_outcome_discarded",
                               extra={"execution_id": str(row.id), "status": outcome.status})  # fmt: skip
            final = updated or await session.get(PoExecution, row.id)
        assert final is not None
        logger.info(
            "po_execution",
            extra={
                "execution_id": str(row.id),
                "status": final.status,
                "error_code": final.last_error_code,
                "attempt": final.attempts,
            },
        )
        return _view(final)


@dataclass
class ReconcileReport:
    examined: int = 0
    submitted: int = 0
    not_sent: int = 0
    needs_attention: int = 0
    unchanged: int = 0
    erp_unreachable: int = 0


class Reconciler:
    """Resolves uncertain or stuck executions by asking the ERP about our client reference (FR-4c-6)."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        erp: ErpOrders,
        *,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._sessions = session_factory
        self._erp = erp
        self._clock = clock

    async def run(
        self,
        *,
        stale_after: timedelta = STALE_IN_PROGRESS,
        not_found_grace: timedelta = NOT_FOUND_GRACE,
        limit: int = 100,
    ) -> ReconcileReport:
        now = self._clock()
        report = ReconcileReport()
        async with self._sessions() as session:
            rows = (
                (
                    await session.execute(
                        select(PoExecution)
                        .where(
                            (PoExecution.status == "EXECUTION_UNCERTAIN")
                            | (
                                (PoExecution.status == "IN_PROGRESS")
                                & (PoExecution.updated_at < now - stale_after)
                            )
                        )
                        .order_by(PoExecution.updated_at)
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
        for row in rows:
            report.examined += 1
            try:
                found = await self._erp.find_order_by_client_reference(row.client_reference)
            except (ErpError, DomainError):
                report.erp_unreachable += 1
                continue
            values: dict[str, Any]
            if found is not None and found.order_total == row.amount:
                values = {
                    "status": "SUBMITTED",
                    "erp_purchase_order_number": found.purchase_order_number,
                    "erp_factory_order_number": found.factory_order_number,
                    "submitted_at": now,
                    "last_error_code": "RECONCILED",
                }
            elif found is not None:
                values = {"status": "NEEDS_ATTENTION", "last_error_code": "ERP_TOTAL_MISMATCH",
                          "erp_purchase_order_number": found.purchase_order_number,
                          "erp_factory_order_number": found.factory_order_number}  # fmt: skip
            elif now - row.updated_at >= not_found_grace and row.attempts >= MAX_ATTEMPTS:
                values = {"status": "NEEDS_ATTENTION", "last_error_code": "REPEATEDLY_NOT_CREATED"}
            elif now - row.updated_at >= not_found_grace:
                values = {"status": "NOT_SENT", "last_error_code": "NOT_FOUND_IN_ERP"}
            else:
                report.unchanged += 1  # too recent to conclude "not sent"
                continue
            async with self._sessions() as session, session.begin():
                # Optimistic guard on status, attempt and timestamp: a retry or another reconciler run that
                # touched the row since we read it wins, and our (stale) conclusion is dropped (R4c-01).
                applied = (
                    await session.execute(
                        update(PoExecution)
                        .where(
                            PoExecution.id == row.id,
                            PoExecution.status == row.status,
                            PoExecution.attempts == row.attempts,
                            PoExecution.updated_at == row.updated_at,
                        )
                        .values(**values, updated_at=now, reconciled_at=now)
                        .returning(PoExecution.id)
                    )
                ).scalar_one_or_none()
            if applied is None:
                report.unchanged += 1
                logger.info("po_reconcile_skipped_stale", extra={"execution_id": str(row.id)})
                continue
            counter = {"SUBMITTED": "submitted", "NOT_SENT": "not_sent", "NEEDS_ATTENTION": "needs_attention"}
            setattr(report, counter[values["status"]], getattr(report, counter[values["status"]]) + 1)
            logger.info("po_reconciled", extra={"execution_id": str(row.id), "status": values["status"]})
        return report
