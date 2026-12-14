"""Spec 4c on real PostgreSQL with a scripted ERP: claim-before-send, idempotency matrix, uncertainty,
integrity, concurrency and reconciliation (AC4c-03..05)."""

import asyncio
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops.db.models import PoExecution, PurchaseOrderDraft
from promoops.identity_demo import demo_user_id
from promoops.integrations.legacy_erp import (
    ErpOrderReference,
    ErpSubmitOrder,
    ErpSubmitResult,
    ErpUnavailableError,
)
from promoops.purchasing.domain import ApprovalIntegrityError
from promoops.purchasing.execution import (
    ApprovalNotApprovedError,
    ApprovalNotFoundForExecutionError,
    ExecutionExistsError,
    ExecutionService,
    IdempotencyKeyReusedError,
    Reconciler,
    erp_order,
)
from tests.integration.test_purchasing import LATER, OLIVIA, RITA, issue_quote, service

pytestmark = pytest.mark.docker


class FakeErp:
    def __init__(self, *outcomes: ErpSubmitResult) -> None:
        self.outcomes = list(outcomes)
        self.sent: list[ErpSubmitOrder] = []
        self.orders: dict[str, ErpOrderReference] = {}
        self.lookup_fails = False

    async def submit_purchase_order(self, order: ErpSubmitOrder) -> ErpSubmitResult:
        self.sent.append(order)
        await asyncio.sleep(0)
        result = self.outcomes.pop(0) if self.outcomes else ErpSubmitResult(
            "ACCEPTED", "PO-700123", "F7000123", order.order_total)  # fmt: skip
        if (
            result.outcome in ("ACCEPTED", "DUPLICATE", "UNCERTAIN")
            and result.error_code != "LOST_BEFORE_COMMIT"
        ):
            self.orders[order.client_reference] = ErpOrderReference(
                "PO-700123", "F7000123", order.order_total
            )
        return result

    async def find_order_by_client_reference(self, client_reference: str) -> ErpOrderReference | None:
        if self.lookup_fails:
            raise ErpUnavailableError("down")
        return self.orders.get(client_reference)


async def approved(sessions: async_sessionmaker[AsyncSession]) -> uuid.UUID:
    svc = service(sessions)
    draft = await svc.create_draft(RITA, await issue_quote(sessions, RITA), "C1001")
    request = await svc.submit_for_approval(RITA, draft.draft_id)
    await svc.decide(OLIVIA, request.approval_id, approve=True, digest=request.payload_digest, note=None)
    return request.approval_id


def executor(sessions: async_sessionmaker[AsyncSession], erp: FakeErp, at: Any = LATER) -> ExecutionService:
    return ExecutionService(sessions, erp, clock=lambda: at)


def new_key() -> str:
    """Idempotency keys are global (UNIQUE): every test needs its own (the DB is shared per session)."""
    return f"key-{uuid.uuid4().hex[:24]}"


async def test_submit_and_idempotent_replay(session_factory: async_sessionmaker[AsyncSession]) -> None:
    KEY = new_key()
    approval_id, erp = await approved(session_factory), FakeErp()
    ex = executor(session_factory, erp)
    first = await ex.execute(RITA, approval_id, KEY)
    assert (first.status, first.erp_purchase_order_number, first.attempts) == ("SUBMITTED", "PO-700123", 1)
    again = await ex.execute(RITA, approval_id, KEY)
    assert again.execution_id == first.execution_id and len(erp.sent) == 1  # never sent twice
    with pytest.raises(ExecutionExistsError):
        await ex.execute(RITA, approval_id, new_key())
    other = await approved(session_factory)
    with pytest.raises(IdempotencyKeyReusedError):
        await ex.execute(RITA, other, KEY)
    sent = erp.sent[0]
    assert (
        sent.order_total == first.amount and sum(line.extended_amount for line in sent.lines) == first.amount
    )
    assert sent.client_reference == first.client_reference and sent.customer_number == "C1001"


async def test_uncertain_is_never_resent_and_reconciliation_finds_it(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    KEY = new_key()
    approval_id, erp = (
        await approved(session_factory),
        FakeErp(ErpSubmitResult("UNCERTAIN", error_code="ERP_TIMEOUT")),
    )
    ex = executor(session_factory, erp)
    first = await ex.execute(RITA, approval_id, KEY)
    assert first.status == "EXECUTION_UNCERTAIN" and "Do not submit it again" in first.message
    assert (await ex.execute(RITA, approval_id, KEY)).status == "EXECUTION_UNCERTAIN" and len(erp.sent) == 1
    report = await Reconciler(session_factory, erp, clock=lambda: LATER).run()
    assert report.submitted == 1
    assert (await ex.get(RITA, approval_id)).erp_purchase_order_number == "PO-700123"


async def test_uncertain_not_found_becomes_not_sent_only_after_grace(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    KEY = new_key()
    approval_id = await approved(session_factory)
    erp = FakeErp(ErpSubmitResult("UNCERTAIN", error_code="LOST_BEFORE_COMMIT"))
    await executor(session_factory, erp).execute(RITA, approval_id, KEY)
    early = await Reconciler(session_factory, erp, clock=lambda: LATER + timedelta(seconds=5)).run()
    assert early.unchanged == 1
    erp.lookup_fails = True
    assert (
        await Reconciler(session_factory, erp, clock=lambda: LATER + timedelta(minutes=5)).run()
    ).erp_unreachable == 1
    erp.lookup_fails = False
    late = await Reconciler(session_factory, erp, clock=lambda: LATER + timedelta(minutes=5)).run()
    assert late.not_sent == 1
    retried = await executor(session_factory, erp, at=LATER + timedelta(minutes=6)).execute(
        RITA, approval_id, KEY
    )
    assert (retried.status, retried.attempts) == ("SUBMITTED", 2) and len(erp.sent) == 2


async def test_not_sent_retries_and_rejected_is_terminal(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    KEY = new_key()
    approval_id = await approved(session_factory)
    erp = FakeErp(ErpSubmitResult("NOT_SENT", error_code="ERP_UNAVAILABLE"))
    ex = executor(session_factory, erp)
    assert (await ex.execute(RITA, approval_id, KEY)).status == "NOT_SENT"
    assert (await ex.execute(RITA, approval_id, KEY)).status == "SUBMITTED"
    rejected_id = await approved(session_factory)
    erp2 = FakeErp(ErpSubmitResult("REJECTED", error_code="ERP_REJECTED_210"))
    ex2 = executor(session_factory, erp2)
    key = new_key()
    assert (await ex2.execute(RITA, rejected_id, key)).status == "REJECTED"
    assert (await ex2.execute(RITA, rejected_id, key)).status == "REJECTED" and len(erp2.sent) == 1


async def test_preconditions(session_factory: async_sessionmaker[AsyncSession]) -> None:
    KEY = new_key()
    svc = service(session_factory)
    draft = await svc.create_draft(RITA, await issue_quote(session_factory, RITA), "C1001")
    pending = await svc.submit_for_approval(RITA, draft.draft_id)
    ex = executor(session_factory, FakeErp())
    with pytest.raises(ApprovalNotApprovedError):
        await ex.execute(RITA, pending.approval_id, KEY)
    approval_id = await approved(session_factory)
    with pytest.raises(ApprovalNotFoundForExecutionError):  # not the requester
        await ex.execute(f"user:{demo_user_id('sam.support')}", approval_id, KEY)
    # Draft edited after approval: the approved payload no longer follows from it (review R4b-11).
    async with session_factory.begin() as session:
        from promoops.db.models import ApprovalRequest

        approval = await session.get(ApprovalRequest, approval_id)
        assert approval is not None
        await session.execute(
            update(PurchaseOrderDraft)
            .where(PurchaseOrderDraft.id == approval.draft_id)
            .values(customer_number="C1002")
        )
    with pytest.raises(ApprovalIntegrityError):
        await ex.execute(RITA, approval_id, new_key())
    async with session_factory() as session:
        claimed = (
            await session.execute(select(PoExecution).where(PoExecution.approval_id == approval_id))
        ).first()
    assert claimed is None  # nothing claimed, nothing sent


async def test_concurrent_executions_send_once(session_factory: async_sessionmaker[AsyncSession]) -> None:
    KEY = new_key()
    approval_id, erp = await approved(session_factory), FakeErp()
    ex = executor(session_factory, erp)
    results = await asyncio.gather(
        *(ex.execute(RITA, approval_id, KEY) for _ in range(5)), return_exceptions=True
    )
    assert len(erp.sent) == 1
    assert not [r for r in results if isinstance(r, BaseException)]
    assert len({r.execution_id for r in results if not isinstance(r, BaseException)}) == 1


async def test_two_keys_racing_on_one_approval(session_factory: async_sessionmaker[AsyncSession]) -> None:
    approval_id, erp = await approved(session_factory), FakeErp()
    ex = executor(session_factory, erp)
    results = await asyncio.gather(ex.execute(RITA, approval_id, new_key()), ex.execute(RITA, approval_id, new_key()),
                                   return_exceptions=True)  # fmt: skip
    assert len(erp.sent) == 1
    assert sum(isinstance(r, ExecutionExistsError) for r in results) == 1


async def test_tampered_approval_payload_is_never_sent(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from promoops.db.models import ApprovalRequest

    approval_id, erp = await approved(session_factory), FakeErp()
    async with session_factory.begin() as session:
        row = await session.get(ApprovalRequest, approval_id)
        assert row is not None
        await session.execute(update(ApprovalRequest).where(ApprovalRequest.id == approval_id)
                              .values(payload={**row.payload, "customer_number": "C1002"}))  # fmt: skip
    with pytest.raises(ApprovalIntegrityError):
        await executor(session_factory, erp).execute(RITA, approval_id, new_key())
    assert erp.sent == []


async def test_reconciler_drops_a_stale_conclusion(session_factory: async_sessionmaker[AsyncSession]) -> None:
    """Review R4c-01 (ABA): a retry touches the row while the reconciler waits on the ERP lookup."""
    approval_id = await approved(session_factory)
    erp = FakeErp(ErpSubmitResult("UNCERTAIN", error_code="LOST_BEFORE_COMMIT"))
    view = await executor(session_factory, erp).execute(RITA, approval_id, new_key())

    class RacingErp(FakeErp):
        async def find_order_by_client_reference(self, client_reference: str) -> ErpOrderReference | None:
            async with session_factory.begin() as session:  # a concurrent retry bumps the attempt
                await session.execute(update(PoExecution).where(PoExecution.id == view.execution_id)
                                      .values(attempts=PoExecution.attempts + 1, updated_at=LATER + timedelta(seconds=1)))  # fmt: skip
            return None

    report = await Reconciler(session_factory, RacingErp(), clock=lambda: LATER + timedelta(minutes=5)).run()
    assert report.unchanged >= 1
    async with session_factory() as session:
        row = await session.get(PoExecution, view.execution_id)
    assert row is not None and row.status == "EXECUTION_UNCERTAIN" and row.attempts == 2


async def test_repeatedly_not_created_escalates(session_factory: async_sessionmaker[AsyncSession]) -> None:
    approval_id = await approved(session_factory)
    erp = FakeErp(ErpSubmitResult("UNCERTAIN", error_code="LOST_BEFORE_COMMIT"))
    view = await executor(session_factory, erp).execute(RITA, approval_id, new_key())
    async with session_factory.begin() as session:
        await session.execute(
            update(PoExecution).where(PoExecution.id == view.execution_id).values(attempts=3)
        )
    await Reconciler(session_factory, erp, clock=lambda: LATER + timedelta(minutes=5)).run()
    async with session_factory() as session:
        row = await session.get(PoExecution, view.execution_id)
    assert row is not None and (row.status, row.last_error_code) == (
        "NEEDS_ATTENTION",
        "REPEATEDLY_NOT_CREATED",
    )


async def test_stale_in_progress_and_total_mismatch(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    KEY = new_key()
    approval_id = await approved(session_factory)
    erp = FakeErp(ErpSubmitResult("UNCERTAIN", error_code="ERP_TIMEOUT"))
    await executor(session_factory, erp).execute(RITA, approval_id, KEY)
    erp.orders = {k: ErpOrderReference(v.purchase_order_number, v.factory_order_number, Decimal("1.00"))
                  for k, v in erp.orders.items()}  # fmt: skip
    report = await Reconciler(session_factory, erp, clock=lambda: LATER).run()
    assert report.needs_attention >= 1
    async with session_factory() as session:
        mismatch = (
            await session.execute(select(PoExecution).where(PoExecution.approval_id == approval_id))
        ).scalar_one()
    # The ERP's numbers are kept for the person who resolves it (review R4c-09).
    assert (mismatch.status, mismatch.erp_purchase_order_number) == ("NEEDS_ATTENTION", "PO-700123")
    # A claim left IN_PROGRESS by a crash is reconciled once stale.
    crashed = await approved(session_factory)
    async with session_factory.begin() as session:
        from promoops.db.models import ApprovalRequest

        appr = await session.get(ApprovalRequest, crashed)
        assert appr is not None
        session.add(PoExecution(id=uuid.uuid4(), approval_id=crashed, draft_id=appr.draft_id, requester=RITA,
                                client_reference=appr.payload["client_reference"], idempotency_key=new_key(),
                                payload_digest=appr.payload_digest, amount=appr.amount, currency="USD",
                                status="IN_PROGRESS", attempts=1, created_at=LATER, updated_at=LATER))  # fmt: skip
    await Reconciler(session_factory, FakeErp(), clock=lambda: LATER + timedelta(minutes=3)).run()
    async with session_factory() as session:
        stuck = (
            await session.execute(select(PoExecution).where(PoExecution.approval_id == crashed))
        ).scalar_one()
    assert (stuck.status, stuck.last_error_code) == ("NOT_SENT", "NOT_FOUND_IN_ERP")


def test_erp_order_is_derived_from_the_approved_payload() -> None:
    payload = {"client_reference": "PRO-ABCDEFGHIJ", "customer_number": "C1001", "currency": "USD", "amount": "11022.00",
               "content": {"deadline_date": "2026-12-24", "lines": [
                   {"kind": "MERCHANDISE", "sku": "WB-100-BLUE", "quantity": 2000, "amount": "9700.00"},
                   {"kind": "SETUP", "decoration_method_code": "SP", "amount": "50.00"},
                   {"kind": "RUN_CHARGES", "decoration_method_code": "SP", "amount": "500.00"},
                   {"kind": "FREIGHT", "origin_warehouse_code": "ORL-01", "service_level": "GROUND", "cartons": 63,
                    "amount": "562.00"},
                   {"kind": "FREIGHT", "origin_warehouse_code": "TPA-01", "service_level": "GROUND", "cartons": 21,
                    "amount": "210.00"}]}}  # fmt: skip
    order = erp_order(payload)
    assert [line.item_number for line in order.lines] == [
        "WB-100-BLUE",
        "SETUP-SP",
        "RUN-SP",
        "FRT-ORL-01",
        "FRT-TPA-01",
    ]
    assert order.order_total == Decimal("11022.00") and str(order.requested_in_hands_date) == "2026-12-24"
    # Every non-merchandise charge is one unit at its exact amount (4-decimal ERP unit prices).
    assert all(line.quantity == 1 for line in order.lines[1:])
    assert all(
        line.extended_amount / line.quantity
        == (line.extended_amount / line.quantity).quantize(Decimal("0.0001"))
        for line in order.lines
    )
    payload["amount"] = "11023.00"
    with pytest.raises(ApprovalIntegrityError):
        erp_order(payload)


def test_orders_outside_the_erp_contract_are_refused_before_claiming() -> None:
    from promoops.purchasing.execution import ErpContractViolationError

    line = {"kind": "MERCHANDISE", "sku": "WB-100-BLUE", "quantity": 1, "amount": "1.00"}
    payload = {"client_reference": "PRO-ABCDEFGHIJ", "customer_number": "C1001", "currency": "USD", "amount": "51.00",
               "content": {"deadline_date": "2026-12-24", "lines": [line] * 51}}  # fmt: skip
    with pytest.raises(ErpContractViolationError):
        erp_order(payload)


def test_in_band_codes_are_classified_conservatively() -> None:
    """Review R4c-02: only known business rejections are terminal."""
    from types import SimpleNamespace as NS

    from pydantic import SecretStr

    from promoops.integrations.legacy_erp import LegacyErpClient
    from tests.conftest import ERP_WSDL

    client = LegacyErpClient(
        wsdl_path=ERP_WSDL, endpoint_url="http://unused/", username="u", password=SecretStr("p")
    )
    outcomes = {
        code: client._submit_result(NS(ErrorMessage=NS(code=code))) for code in (100, 105, 210, 220, 230, 999)
    }
    assert {c: (o.outcome, o.error_code) for c, o in outcomes.items()} == {
        100: ("REJECTED", "ERP_REJECTED_100"), 105: ("NOT_SENT", "ERP_AUTH_FAILED"),
        210: ("REJECTED", "ERP_REJECTED_210"), 220: ("REJECTED", "ERP_REJECTED_220"),
        230: ("CONFLICT", "ERP_REFERENCE_CONFLICT"), 999: ("UNCERTAIN", "ERP_UNKNOWN_ERROR_999"),
    }  # fmt: skip


async def test_not_sent_can_be_retried_under_a_new_key_by_its_requester(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Review R7A-02: a caller that lost the original key (a later agent run) must not be stuck for good."""
    approval_id = await approved(session_factory)
    erp = FakeErp(ErpSubmitResult("NOT_SENT", error_code="ERP_UNAVAILABLE"))
    ex = executor(session_factory, erp)
    first = await ex.execute(RITA, approval_id, new_key())
    assert first.status == "NOT_SENT"
    # A key that already belongs to another of the requester's executions is still refused.
    other_approval = await approved(session_factory)
    taken = new_key()
    assert (await ex.execute(RITA, other_approval, taken)).status == "SUBMITTED"
    with pytest.raises(IdempotencyKeyReusedError):
        await ex.execute(RITA, approval_id, taken)
    retry_key = new_key()
    retried = await ex.execute(RITA, approval_id, retry_key)
    assert (retried.execution_id, retried.status, retried.attempts) == (first.execution_id, "SUBMITTED", 2)
    # Once it reached the ERP, another key is refused again and the retry key replays.
    with pytest.raises(ExecutionExistsError):
        await ex.execute(RITA, approval_id, new_key())
    assert (await ex.execute(RITA, approval_id, retry_key)).status == "SUBMITTED"
    assert len(erp.sent) == 3  # first attempt, the other approval, the retry: nothing twice
