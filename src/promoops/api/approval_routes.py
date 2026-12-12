"""API routes for human approval of purchase-order drafts (spec 4b, FR-4b-4..6).

Approval exists only here: there is no MCP tool for it, the scope is granted only to operations managers,
and only tokens from human login clients are accepted.
"""

import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Query

from promoops.api.agent_routes import HUMAN_CLIENTS, owner_of
from promoops.purchasing.domain import (
    ApprovalExpiredError,
    ApprovalIntegrityError,
    ApprovalNotFoundError,
    ApprovalNotPendingError,
    DigestMismatchError,
    PurchasingError,
    SelfApprovalError,
)
from promoops.purchasing.schemas import ApprovalStatus, ApprovalView, ApproveRequest, RejectRequest
from promoops.purchasing.service import PurchasingService
from promoops.security.jwt import Principal
from promoops.security.scopes import ORDERS_APPROVE

logger = logging.getLogger(__name__)

_STATUS = {
    ApprovalNotFoundError: 404,
    SelfApprovalError: 403,
    ApprovalNotPendingError: 409,
    ApprovalExpiredError: 409,
    DigestMismatchError: 409,
    ApprovalIntegrityError: 409,
}


def register_approval_routes(
    app: FastAPI,
    *,
    scoped: Callable[..., Callable[..., Awaitable[Principal]]],
    problem: Callable[..., Exception],
    purchasing: PurchasingService,
    executions: Callable[[list[uuid.UUID]], Awaitable[dict[uuid.UUID, Any]]] | None = None,
) -> None:
    requires_approve = scoped(ORDERS_APPROVE)

    def human(p: Principal) -> str:
        if p.client_id not in HUMAN_CLIENTS:
            raise problem(403, "HUMAN_TOKEN_REQUIRED", "Approvals are decided by a person.")
        return owner_of(p)

    def failure(exc: PurchasingError, *, actor: str, approval_id: uuid.UUID, action: str) -> Exception:
        details = {"actor": actor, "approval_id": str(approval_id), "action": action, "error_code": exc.code}
        logger.info("approval_decision_refused", extra=details)
        return problem(_STATUS.get(type(exc), 409), exc.code, exc.message)

    async def with_execution(views: list[ApprovalView]) -> list[ApprovalView]:
        """Approval history shows what happened next in the ERP (spec 5, FR-5-5)."""
        if executions is None or not views:
            return views
        found = await executions([v.approval_id for v in views])
        return [
            v.model_copy(
                update={
                    "execution_status": e.status,
                    "erp_purchase_order_number": e.erp_purchase_order_number,
                }
            )
            if (e := found.get(v.approval_id)) is not None
            else v
            for v in views
        ]

    @app.get("/api/v1/approvals", response_model=list[ApprovalView], tags=["approvals"],
             summary="List approval requests (pending by default)")  # fmt: skip
    async def list_approvals(
        p: Annotated[Principal, Depends(requires_approve)],
        status: Annotated[ApprovalStatus, Query()] = "PENDING",
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> list[ApprovalView]:
        human(p)
        return await with_execution(await purchasing.list_approvals(status, limit=limit))

    @app.get("/api/v1/approvals/{approval_id}", response_model=ApprovalView, tags=["approvals"])
    async def get_approval(
        approval_id: uuid.UUID, p: Annotated[Principal, Depends(requires_approve)]
    ) -> ApprovalView:
        human(p)
        try:
            return (await with_execution([await purchasing.get_approval(approval_id)]))[0]
        except PurchasingError as exc:
            raise failure(exc, actor=owner_of(p), approval_id=approval_id, action="read") from None

    @app.post("/api/v1/approvals/{approval_id}/approve", response_model=ApprovalView, tags=["approvals"],
              summary="Approve exactly the payload you reviewed (send its digest)")  # fmt: skip
    async def approve(
        approval_id: uuid.UUID, body: ApproveRequest, p: Annotated[Principal, Depends(requires_approve)]
    ) -> ApprovalView:
        approver = human(p)
        try:
            decided = await purchasing.decide(
                approver, approval_id, approve=True, digest=body.payload_digest, note=body.note
            )
        except PurchasingError as exc:
            raise failure(exc, actor=approver, approval_id=approval_id, action="approve") from None
        logger.info(
            "approval_decision",
            extra={"actor": approver, "approval_id": str(approval_id), "action": "approve"},
        )
        return decided

    @app.post("/api/v1/approvals/{approval_id}/reject", response_model=ApprovalView, tags=["approvals"])
    async def reject(
        approval_id: uuid.UUID, body: RejectRequest, p: Annotated[Principal, Depends(requires_approve)]
    ) -> ApprovalView:
        approver = human(p)
        try:
            decided = await purchasing.decide(
                approver, approval_id, approve=False, digest=None, note=body.note
            )
        except PurchasingError as exc:
            raise failure(exc, actor=approver, approval_id=approval_id, action="reject") from None
        logger.info(
            "approval_decision",
            extra={"actor": approver, "approval_id": str(approval_id), "action": "reject"},
        )
        return decided
