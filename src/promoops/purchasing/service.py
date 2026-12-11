"""Drafts and approvals (spec 4b). Identity arrives as `owner` = `user:<sub>` from a verified token.

State transitions are single SQL statements with status preconditions, so concurrent decisions have one
winner. Ownership is part of every query: another user's quote or draft is indistinguishable from none.
"""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops.db.models import AgentRun, ApprovalRequest, CustomerAssignment, PurchaseOrderDraft, Quote
from promoops.logistics.calendar import BusinessCalendar
from promoops.purchasing.domain import (
    ApprovalExpiredError,
    ApprovalIntegrityError,
    ApprovalNotFoundError,
    ApprovalNotPendingError,
    CustomerNotAssignedError,
    DigestMismatchError,
    DraftExistsError,
    DraftNotFoundError,
    DraftNotSubmittableError,
    QuoteExpiredError,
    QuoteNotActionableError,
    QuoteNotFoundError,
    SelfApprovalError,
    approval_payload,
    draft_content,
    new_client_reference,
    payload_digest,
)
from promoops.purchasing.schemas import (
    ApprovalRequestView,
    ApprovalStatus,
    ApprovalView,
    DraftLineView,
    PurchaseOrderDraftView,
)
from promoops.quoting.replay import QuoteIntegrityError, verify_quote

APPROVAL_VALIDITY = timedelta(hours=24)
USER_PREFIX = "user:"


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _draft_view(d: PurchaseOrderDraft) -> PurchaseOrderDraftView:
    lines = [
        DraftLineView(
            kind=line["kind"],
            amount=Decimal(line["amount"]),
            details={k: v for k, v in line.items() if k not in ("kind", "amount")},
        )
        for line in d.content["lines"]
    ]
    return PurchaseOrderDraftView(
        draft_id=d.id,
        client_reference=d.client_reference,
        status=d.status,
        quote_id=d.quote_id,
        customer_number=d.customer_number,
        customer_name=d.customer_name,
        lines=lines,
        amount=d.amount,
        currency=d.currency,
        ship_date=d.content["ship_date"],
        deadline_date=d.content["deadline_date"],
        created_at=d.created_at,
    )


def _approval_view(a: ApprovalRequest, *, integrity_verified: bool = True) -> ApprovalView:
    return ApprovalView(
        approval_id=a.id,
        draft_id=a.draft_id,
        status=a.status,
        payload_digest=a.payload_digest,
        amount=a.amount,
        currency=a.currency,
        expires_at=a.expires_at,
        requester=a.requester,
        payload=a.payload,
        created_at=a.created_at,
        decided_by=a.decided_by,
        decided_at=a.decided_at,
        decision_note=a.decision_note,
        integrity_verified=integrity_verified,
    )


def _request_view(a: ApprovalRequest) -> ApprovalRequestView:
    return ApprovalRequestView(**_approval_view(a).model_dump(include=set(ApprovalRequestView.model_fields)))


class PurchasingService:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        calendar: BusinessCalendar,
        business_time_zone: str = "America/New_York",
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._sessions = session_factory
        self._calendar = calendar
        self._tz = business_time_zone
        self._clock = clock

    # ------------------------------------------------------------------------------------------- drafts

    async def create_draft(
        self, owner: str, quote_id: uuid.UUID, customer_number: str
    ) -> PurchaseOrderDraftView:
        now = self._clock()
        subject = owner.removeprefix(USER_PREFIX)
        async with self._sessions() as session:
            row = (
                await session.execute(
                    select(Quote)
                    .join(AgentRun, AgentRun.id == Quote.run_id)
                    .where(Quote.id == quote_id, AgentRun.requested_by == owner)
                )
            ).scalar_one_or_none()
            if row is None or not owner.startswith(USER_PREFIX):
                raise QuoteNotFoundError("No such quote among yours.")
            assignment = await session.get(CustomerAssignment, (subject, customer_number))
            if assignment is None:
                raise CustomerNotAssignedError(f"Customer {customer_number} is not assigned to you.")
            existing = (
                await session.execute(
                    select(PurchaseOrderDraft).where(PurchaseOrderDraft.quote_id == quote_id)
                )
            ).scalar_one_or_none()
            if existing is not None:
                if existing.requester == owner and existing.customer_number == customer_number:
                    return _draft_view(existing)  # idempotent repeat
                raise DraftExistsError("A draft already exists for this quote.")
            quote = await verify_quote(
                row.payload,
                row.evidence,
                stored_digest=row.evidence_sha256,
                calendar=self._calendar,
                business_time_zone=self._tz,
            )
            # The row's columns are only an index: every one we rely on must agree with the verified
            # document, and every value below is taken from that document (review R4b-01/02).
            if (quote.quote_id, quote.verdict, quote.grand_total, quote.currency, quote.expires_at) != (
                row.id,
                row.verdict,
                row.grand_total,
                row.currency,
                row.expires_at,
            ):
                raise QuoteIntegrityError("The stored quote row disagrees with its own verified document.")
            if quote.verdict not in ("FEASIBLE", "AT_RISK") or quote.grand_total is None:
                raise QuoteNotActionableError("Only feasible or at-risk quotes can become drafts.")
            if quote.expires_at is None or quote.expires_at <= now:
                raise QuoteExpiredError("The quote has expired; prepare a new one.")
            draft = PurchaseOrderDraft(
                id=uuid.uuid4(),
                quote_id=quote_id,
                requester=owner,
                customer_number=customer_number,
                customer_name=assignment.customer_name,
                client_reference=new_client_reference(),
                status="DRAFT",
                amount=quote.grand_total,
                currency=quote.currency,
                content=draft_content(quote),
                created_at=now,
                updated_at=now,
            )
            session.add(draft)
            try:
                await session.commit()
            except IntegrityError:  # a concurrent call created it first (review R4b-08)
                await session.rollback()
                winner = (
                    await session.execute(
                        select(PurchaseOrderDraft).where(PurchaseOrderDraft.quote_id == quote_id)
                    )
                ).scalar_one_or_none()
                if (
                    winner is not None
                    and winner.requester == owner
                    and winner.customer_number == customer_number
                ):
                    return _draft_view(winner)
                raise DraftExistsError("A draft already exists for this quote.") from None
            return _draft_view(draft)

    async def submit_for_approval(self, owner: str, draft_id: uuid.UUID) -> ApprovalRequestView:
        now = self._clock()
        async with self._sessions() as session, session.begin():
            draft = (
                await session.execute(
                    select(PurchaseOrderDraft)
                    .where(PurchaseOrderDraft.id == draft_id, PurchaseOrderDraft.requester == owner)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if draft is None:
                raise DraftNotFoundError("No such draft among yours.")
            existing = (
                await session.execute(select(ApprovalRequest).where(ApprovalRequest.draft_id == draft_id))
            ).scalar_one_or_none()
            if existing is not None:
                return _request_view(existing)  # idempotent repeat
            if draft.status != "DRAFT":
                raise DraftNotSubmittableError(f"The draft is {draft.status}.")
            # Taken from the draft content, which the approval digest binds (review R4b-01).
            quote_expiry = datetime.fromisoformat(draft.content["quote_expires_at"])
            if quote_expiry <= now:
                raise QuoteExpiredError("The quote behind this draft has expired; prepare a new one.")
            payload = approval_payload(
                draft_id=draft.id,
                quote_id=draft.quote_id,
                client_reference=draft.client_reference,
                requester=draft.requester,
                customer_number=draft.customer_number,
                customer_name=draft.customer_name,
                amount=draft.amount,
                currency=draft.currency,
                content=draft.content,
            )
            approval = ApprovalRequest(
                id=uuid.uuid4(),
                draft_id=draft.id,
                requester=owner,
                payload=payload,
                payload_digest=payload_digest(payload),
                amount=draft.amount,
                currency=draft.currency,
                status="PENDING",
                created_at=now,
                expires_at=min(now + APPROVAL_VALIDITY, quote_expiry),
            )
            session.add(approval)
            draft.status, draft.updated_at = "PENDING_APPROVAL", now
        return _request_view(approval)

    # ------------------------------------------------------------------------------------------- approvals

    async def _expire_stale(self, session: AsyncSession, now: datetime) -> None:
        expired = (
            (
                await session.execute(
                    update(ApprovalRequest)
                    .where(ApprovalRequest.status == "PENDING", ApprovalRequest.expires_at <= now)
                    .values(status="EXPIRED")
                    .returning(ApprovalRequest.draft_id)
                )
            )
            .scalars()
            .all()
        )
        if expired:
            await session.execute(
                update(PurchaseOrderDraft)
                .where(PurchaseOrderDraft.id.in_(expired), PurchaseOrderDraft.status == "PENDING_APPROVAL")
                .values(status="EXPIRED", updated_at=now)
            )

    async def list_approvals(self, status: ApprovalStatus, *, limit: int = 50) -> list[ApprovalView]:
        now = self._clock()
        async with self._sessions() as session, session.begin():
            await self._expire_stale(session, now)
            rows = (
                (
                    await session.execute(
                        select(ApprovalRequest)
                        .where(ApprovalRequest.status == status)
                        .order_by(ApprovalRequest.created_at)
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
            return [_approval_view(r, integrity_verified=await self._intact(session, r)) for r in rows]

    async def get_approval(self, approval_id: uuid.UUID) -> ApprovalView:
        now = self._clock()
        async with self._sessions() as session, session.begin():
            await self._expire_stale(session, now)
            row = await session.get(ApprovalRequest, approval_id)
            if row is None:
                raise ApprovalNotFoundError("No such approval request.")
            return _approval_view(row, integrity_verified=await self._intact(session, row))

    @staticmethod
    async def _intact(session: AsyncSession, row: ApprovalRequest) -> bool:
        """The stored payload hashes to the stored digest, and the draft still produces that same payload
        (review R4b-04): what a manager reads is exactly what the digest binds."""
        draft = await session.get(PurchaseOrderDraft, row.draft_id)
        if draft is None:
            return False
        expected = approval_payload(
            draft_id=draft.id,
            quote_id=draft.quote_id,
            client_reference=draft.client_reference,
            requester=draft.requester,
            customer_number=draft.customer_number,
            customer_name=draft.customer_name,
            amount=draft.amount,
            currency=draft.currency,
            content=draft.content,
        )
        return payload_digest(row.payload) == row.payload_digest == payload_digest(expected)

    async def decide(
        self, approver: str, approval_id: uuid.UUID, *, approve: bool, digest: str | None, note: str | None
    ) -> ApprovalView:
        now = self._clock()
        new_status = "APPROVED" if approve else "REJECTED"
        # Committed on its own, so an expired request is recorded as EXPIRED even though this decision
        # fails (review R4b-05).
        async with self._sessions() as session, session.begin():
            await self._expire_stale(session, now)
        async with self._sessions() as session, session.begin():
            row = await session.get(ApprovalRequest, approval_id)
            if row is None:
                raise ApprovalNotFoundError("No such approval request.")
            if row.requester == approver:
                raise SelfApprovalError("You cannot decide on your own request.")
            if row.status == "EXPIRED":
                raise ApprovalExpiredError("The request expired before a decision.")
            if approve and not await self._intact(session, row):
                raise ApprovalIntegrityError("The approval payload does not match its draft or digest.")
            conditions: list[Any] = [
                ApprovalRequest.id == approval_id,
                ApprovalRequest.status == "PENDING",
                ApprovalRequest.expires_at > now,
                ApprovalRequest.requester != approver,
            ]
            if approve:
                conditions.append(ApprovalRequest.payload_digest == digest)
            won = (
                await session.execute(
                    update(ApprovalRequest)
                    .where(*conditions)
                    .values(status=new_status, decided_by=approver, decided_at=now, decision_note=note)
                    .returning(ApprovalRequest.id)
                    .execution_options(synchronize_session=False)
                )
            ).scalar_one_or_none()
            if won is None:
                await session.refresh(row)
                if row.status == "EXPIRED" or (row.status == "PENDING" and row.expires_at <= now):
                    raise ApprovalExpiredError("The request expired before a decision.")
                if row.status != "PENDING":
                    raise ApprovalNotPendingError(f"The request is already {row.status}.")
                raise DigestMismatchError("The payload changed since you reviewed it; review it again.")
            await session.execute(
                update(PurchaseOrderDraft)
                .where(PurchaseOrderDraft.id == row.draft_id, PurchaseOrderDraft.status == "PENDING_APPROVAL")
                .values(status=new_status, updated_at=now)
            )
            await session.refresh(row)
            return _approval_view(row)
