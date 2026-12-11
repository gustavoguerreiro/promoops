"""Spec 4b on real PostgreSQL: drafts, approvals, ownership, integrity, separation of duties, concurrency
(AC4b-02..05). Quotes are issued by the real orchestrator over fake MCP results."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops.agent.orchestrator import AgentOrchestrator
from promoops.agent.providers.scripted import ScriptedProvider
from promoops.agent.runs import SqlQuoteStore, SqlRunRecorder
from promoops.api.app import create_api_app
from promoops.db.models import ApprovalRequest, Quote
from promoops.identity_demo import demo_user_id
from promoops.logistics.calendar import BusinessCalendar
from promoops.purchasing.domain import (
    ApprovalExpiredError,
    ApprovalNotPendingError,
    CustomerNotAssignedError,
    DigestMismatchError,
    DraftExistsError,
    DraftNotFoundError,
    QuoteNotFoundError,
    SelfApprovalError,
)
from promoops.purchasing.service import PurchasingService
from promoops.quoting.replay import QuoteIntegrityError
from tests.agent_fakes import NOW, FakeToolbox
from tests.conftest import JwksServer, TokenFactory, make_settings, make_validator

pytestmark = pytest.mark.docker

PRIMARY = "I need 2,000 customized blue water bottles delivered to Miami within 10 business days. Can we fulfill this order?"
RITA, OLIVIA, SAM = (f"user:{demo_user_id(u)}" for u in ("rita.rep", "olivia.ops", "sam.support"))
LATER = NOW + timedelta(hours=1)  # fake carrier rates expire NOW + 24 h


async def issue_quote(sessions: async_sessionmaker[AsyncSession], owner: str) -> uuid.UUID:
    orch = AgentOrchestrator(ScriptedProvider(), FakeToolbox().factory(), SqlQuoteStore(sessions),
                             recorder=SqlRunRecorder(sessions), clock=lambda: NOW)  # fmt: skip
    run = await orch.run(PRIMARY, requested_by=owner)
    assert run.quotes and run.quotes[0].quote_id is not None
    return run.quotes[0].quote_id


def service(sessions: async_sessionmaker[AsyncSession], at: Any = LATER) -> PurchasingService:
    return PurchasingService(sessions, calendar=BusinessCalendar(), clock=lambda: at)


async def test_full_flow_ownership_and_idempotency(session_factory: async_sessionmaker[AsyncSession]) -> None:
    svc = service(session_factory)
    quote_id = await issue_quote(session_factory, RITA)
    with pytest.raises(QuoteNotFoundError):  # someone else's quote looks like no quote
        await svc.create_draft(SAM, quote_id, "C1001")
    with pytest.raises(CustomerNotAssignedError):
        await svc.create_draft(RITA, quote_id, "C1003")
    draft = await svc.create_draft(RITA, quote_id, "C1001")
    assert (draft.status, str(draft.amount), draft.customer_name) == (
        "DRAFT",
        "11022.00",
        "BLUE HARBOR MARKETING",
    )
    assert (await svc.create_draft(RITA, quote_id, "C1001")).draft_id == draft.draft_id  # idempotent
    with pytest.raises(DraftExistsError):
        await svc.create_draft(RITA, quote_id, "C1002")
    with pytest.raises(DraftNotFoundError):
        await svc.submit_for_approval(SAM, draft.draft_id)
    request = await svc.submit_for_approval(RITA, draft.draft_id)
    assert request.status == "PENDING" and request.amount == draft.amount
    assert (await svc.submit_for_approval(RITA, draft.draft_id)).approval_id == request.approval_id
    approval = await svc.get_approval(request.approval_id)
    assert approval.payload["client_reference"] == draft.client_reference
    assert approval.expires_at == NOW + timedelta(hours=24)  # capped by the quote's expiry (carrier rates)

    with pytest.raises(SelfApprovalError):
        await svc.decide(RITA, request.approval_id, approve=True, digest=request.payload_digest, note=None)
    with pytest.raises(DigestMismatchError):
        await svc.decide(OLIVIA, request.approval_id, approve=True, digest="0" * 64, note=None)
    done = await svc.decide(
        OLIVIA, request.approval_id, approve=True, digest=request.payload_digest, note="ok"
    )
    assert (done.status, done.decided_by) == ("APPROVED", OLIVIA)
    with pytest.raises(ApprovalNotPendingError):
        await svc.decide(OLIVIA, request.approval_id, approve=False, digest=None, note="too late")


async def test_tampered_quote_is_refused(session_factory: async_sessionmaker[AsyncSession]) -> None:
    quote_id = await issue_quote(session_factory, RITA)
    async with session_factory.begin() as session:
        row = await session.get(Quote, quote_id)
        assert row is not None
        payload = dict(row.payload)
        payload["grand_total"] = "10.00"
        await session.execute(update(Quote).where(Quote.id == quote_id).values(payload=payload))
    with pytest.raises(QuoteIntegrityError):
        await service(session_factory).create_draft(RITA, quote_id, "C1001")


async def test_database_refuses_self_approval(session_factory: async_sessionmaker[AsyncSession]) -> None:
    svc = service(session_factory)
    draft = await svc.create_draft(RITA, await issue_quote(session_factory, RITA), "C1001")
    request = await svc.submit_for_approval(RITA, draft.draft_id)
    with pytest.raises(IntegrityError, match="no_self_approval"):
        async with session_factory.begin() as session:
            await session.execute(update(ApprovalRequest).where(ApprovalRequest.id == request.approval_id)
                                  .values(status="APPROVED", decided_by=RITA, decided_at=LATER))  # fmt: skip


async def test_concurrent_decisions_have_one_winner(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    svc = service(session_factory)
    draft = await svc.create_draft(RITA, await issue_quote(session_factory, RITA), "C1001")
    request = await svc.submit_for_approval(RITA, draft.draft_id)
    outcomes = await asyncio.gather(
        *(svc.decide(OLIVIA, request.approval_id, approve=i % 2 == 0, digest=request.payload_digest, note="n")
          for i in range(6)),
        return_exceptions=True,
    )  # fmt: skip
    winners = [o for o in outcomes if not isinstance(o, BaseException)]
    assert len(winners) == 1
    assert all(isinstance(o, ApprovalNotPendingError) for o in outcomes if isinstance(o, BaseException))


async def test_expired_requests_cannot_be_approved(session_factory: async_sessionmaker[AsyncSession]) -> None:
    draft = await service(session_factory).create_draft(
        RITA, await issue_quote(session_factory, RITA), "C1001"
    )
    request = await service(session_factory).submit_for_approval(RITA, draft.draft_id)
    late = service(session_factory, at=NOW + timedelta(days=2))
    with pytest.raises(ApprovalExpiredError):
        await late.decide(OLIVIA, request.approval_id, approve=True, digest=request.payload_digest, note=None)
    assert (await late.get_approval(request.approval_id)).status == "EXPIRED"


# ------------------------------------------------------------------------------------------- API


@pytest.fixture
async def api(session_factory: async_sessionmaker[AsyncSession], database_url: str,
              jwks: dict[str, Any]) -> AsyncIterator[httpx.AsyncClient]:  # fmt: skip
    jwks_http = httpx.AsyncClient(transport=httpx.MockTransport(JwksServer(jwks).handler))
    app = create_api_app(make_settings(database_url), session_factory=session_factory,
                         validator=make_validator("promoops-api", jwks_http), purchasing=service(session_factory))  # fmt: skip
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api.test"
    ) as client:
        yield client
    await jwks_http.aclose()


def manager(make_token: TokenFactory, owner: str = OLIVIA, **kw: Any) -> dict[str, str]:
    args: dict[str, Any] = {"audience": "promoops-api", "scope": "orders:approve",
                            "subject": owner.removeprefix("user:"), "azp": "promoops-e2e-login"}  # fmt: skip
    return {"Authorization": f"Bearer {make_token(**{**args, **kw})}"}


async def test_api_approval_routes(api: httpx.AsyncClient, make_token: TokenFactory,
                                   session_factory: async_sessionmaker[AsyncSession]) -> None:  # fmt: skip
    svc = service(session_factory)
    draft = await svc.create_draft(RITA, await issue_quote(session_factory, RITA), "C1001")
    request = await svc.submit_for_approval(RITA, draft.draft_id)
    url = f"/api/v1/approvals/{request.approval_id}"

    pending = await api.get("/api/v1/approvals", headers=manager(make_token))
    assert pending.status_code == 200 and str(request.approval_id) in {
        a["approval_id"] for a in pending.json()
    }
    assert (await api.get(url, headers=manager(make_token, scope="agent:run"))).status_code == 403
    machine = await api.get(url, headers=manager(make_token, azp="promoops-agent"))
    assert (machine.status_code, machine.json()["title"]) == (403, "HUMAN_TOKEN_REQUIRED")
    own = await api.post(f"{url}/approve", json={"payload_digest": request.payload_digest},
                         headers=manager(make_token, owner=RITA))  # fmt: skip
    assert (own.status_code, own.json()["title"]) == (403, "SELF_APPROVAL_FORBIDDEN")
    stale = await api.post(f"{url}/approve", json={"payload_digest": "f" * 64}, headers=manager(make_token))
    assert (stale.status_code, stale.json()["title"]) == (409, "DIGEST_MISMATCH")
    bad = await api.post(f"{url}/approve", json={"payload_digest": request.payload_digest, "approved_by": "x"},
                         headers=manager(make_token))  # fmt: skip
    assert bad.status_code == 422  # identity cannot be supplied in the body
    ok = await api.post(f"{url}/approve", json={"payload_digest": request.payload_digest, "note": "fine"},
                        headers=manager(make_token))  # fmt: skip
    assert ok.status_code == 200 and ok.json()["status"] == "APPROVED" and ok.json()["decided_by"] == OLIVIA
    again = await api.post(f"{url}/reject", json={"note": "no"}, headers=manager(make_token))
    assert (again.status_code, again.json()["title"]) == (409, "APPROVAL_NOT_PENDING")
    assert (
        await api.get(f"/api/v1/approvals/{uuid.uuid4()}", headers=manager(make_token))
    ).status_code == 404


@pytest.mark.parametrize("change", [
    {"expires_at": NOW + timedelta(days=30)},  # revive an expired quote (review R4b-01)
    {"currency": "EUR"},  # review R4b-02
    {"merchandise_total": "10150.00", "grand_total": "10922.00"},  # consistent row totals, wrong (R4b-03)
])  # fmt: skip
async def test_row_columns_must_agree_with_the_verified_document(
    session_factory: async_sessionmaker[AsyncSession], change: dict[str, Any]
) -> None:
    quote_id = await issue_quote(session_factory, RITA)
    async with session_factory.begin() as session:
        await session.execute(update(Quote).where(Quote.id == quote_id).values(**change))
    with pytest.raises(QuoteIntegrityError):
        await service(session_factory).create_draft(RITA, quote_id, "C1001")


async def test_document_copied_into_another_row_is_refused(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Review R4b-02: quote A's payload and evidence pasted into quote B's row."""
    a, b = await issue_quote(session_factory, RITA), await issue_quote(session_factory, RITA)
    async with session_factory.begin() as session:
        src = await session.get(Quote, a)
        assert src is not None
        await session.execute(update(Quote).where(Quote.id == b).values(
            payload=src.payload, evidence=src.evidence, evidence_sha256=src.evidence_sha256))  # fmt: skip
    with pytest.raises(QuoteIntegrityError):
        await service(session_factory).create_draft(RITA, b, "C1001")


async def test_tampered_approval_payload_cannot_be_approved(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Review R4b-04: what the manager reads must be what the digest binds."""
    from promoops.purchasing.domain import ApprovalIntegrityError

    svc = service(session_factory)
    draft = await svc.create_draft(RITA, await issue_quote(session_factory, RITA), "C1001")
    request = await svc.submit_for_approval(RITA, draft.draft_id)
    async with session_factory.begin() as session:
        row = await session.get(ApprovalRequest, request.approval_id)
        assert row is not None
        await session.execute(update(ApprovalRequest).where(ApprovalRequest.id == request.approval_id)
                              .values(payload={**row.payload, "amount": "1.00"}))  # fmt: skip
    view = await svc.get_approval(request.approval_id)
    assert view.integrity_verified is False
    with pytest.raises(ApprovalIntegrityError):
        await svc.decide(OLIVIA, request.approval_id, approve=True, digest=request.payload_digest, note=None)


async def test_failed_decision_on_an_expired_request_records_expired(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Review R4b-05."""
    svc = service(session_factory)
    draft = await svc.create_draft(RITA, await issue_quote(session_factory, RITA), "C1001")
    request = await svc.submit_for_approval(RITA, draft.draft_id)
    late = service(session_factory, at=NOW + timedelta(days=2))
    with pytest.raises(ApprovalExpiredError):
        await late.decide(OLIVIA, request.approval_id, approve=False, digest=None, note="late")
    async with session_factory() as session:
        row = await session.get(ApprovalRequest, request.approval_id)
    assert row is not None and row.status == "EXPIRED"
