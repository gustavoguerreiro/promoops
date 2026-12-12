"""Contracts of the drafting tools and the approval API (spec 4b §5)."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

CustomerNumber = Annotated[
    str, Field(pattern=r"^C[0-9]{4}$", description="ERP customer number, e.g. 'C1001'.")
]
DraftStatus = Literal["DRAFT", "PENDING_APPROVAL", "APPROVED", "REJECTED", "EXPIRED"]
ApprovalStatus = Literal["PENDING", "APPROVED", "REJECTED", "EXPIRED"]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class DraftLineView(BaseModel):
    kind: Literal["MERCHANDISE", "SETUP", "RUN_CHARGES", "FREIGHT"]
    amount: Decimal
    details: dict[str, Any]


class PurchaseOrderDraftView(BaseModel):
    draft_id: uuid.UUID
    client_reference: str
    status: DraftStatus
    quote_id: uuid.UUID
    customer_number: str
    customer_name: str = Field(description="From our customer assignments, not from the ERP's free text.")
    lines: list[DraftLineView]
    amount: Decimal
    currency: str
    ship_date: date
    deadline_date: date
    created_at: datetime


class ApprovalRequestView(BaseModel):
    approval_id: uuid.UUID
    draft_id: uuid.UUID
    status: ApprovalStatus
    payload_digest: str
    amount: Decimal
    currency: str
    expires_at: datetime


class ApprovalView(ApprovalRequestView):
    requester: str
    payload: dict[str, Any]
    created_at: datetime
    decided_by: str | None
    decided_at: datetime | None
    decision_note: str | None
    integrity_verified: bool = Field(
        default=True,
        description="The payload hashes to its digest and still matches its draft. Never approve if false.",
    )
    execution_status: str | None = Field(default=None, description="ERP execution state once approved (4c).")
    erp_purchase_order_number: str | None = None


class ApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    payload_digest: Digest = Field(description="The digest of the payload you reviewed.")
    note: Note | None = None


class RejectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: Note
