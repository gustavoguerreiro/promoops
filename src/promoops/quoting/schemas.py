"""Contracts of the deterministic fulfillment quote (spec 3 §5)."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from promoops.inventory.schemas import Sku
from promoops.logistics.schemas import PostalCode, ServiceLevel

Verdict = Literal["FEASIBLE", "AT_RISK", "NOT_FEASIBLE"]
Reason = Literal[
    "INSUFFICIENT_STOCK",
    "REQUIRES_SAFETY_STOCK",
    "PRODUCTION_EXCEEDS_DEADLINE",
    "DEADLINE_MISSED",
    "STALE_INVENTORY_DATA",
    "NO_SCHEDULE_SLACK",
]


class FulfillmentQuoteRequest(BaseModel):
    """Inputs only. The model never supplies a price, weight, date or total (spec 3, FR-3-5)."""

    model_config = ConfigDict(extra="forbid")

    sku: Sku
    quantity: Annotated[int, Field(ge=1, le=100_000, description="Units to quote.")]
    decoration_method_code: Annotated[
        str, Field(pattern=r"^[A-Z]{2}$", description="Decoration method code from get_decoration_options.")
    ]
    imprint_colors: Annotated[int, Field(ge=1, le=12, description="Imprint colours per location.")] = 1
    locations: Annotated[int, Field(ge=1, le=4, description="Number of decorated locations.")] = 1
    destination_postal_code: PostalCode
    required_business_days: Annotated[
        int, Field(ge=1, le=40, description="Delivery deadline, in business days from today.")
    ]


class InventorySummary(BaseModel):
    status: str
    can_fulfill: bool
    total_allocatable: int
    shortfall: int
    data_as_of: datetime | None
    stale_data: bool
    allocation: list[dict[str, int | str]] = Field(description="warehouse_code + quantity per line.")


class PricingLines(BaseModel):
    currency: str
    tier_min_quantity: int
    unit_price: Decimal
    product_subtotal: Decimal
    setup_total: Decimal
    run_charge_total: Decimal
    merchandise_total: Decimal
    decorated_unit_price: Decimal
    pricing_version: str


class ShipmentPlan(BaseModel):
    origin_warehouse_code: str
    quantity: int
    cartons: int
    total_weight_lb: Decimal
    service_level: ServiceLevel
    freight_amount: Decimal
    currency: str
    ship_date: date
    transit_business_days: int
    estimated_delivery_date: date
    meets_deadline: bool
    slack_business_days: int = Field(description="Business days between delivery and deadline (0 if late).")
    carrier_quote_expires_at: datetime


class SourceRef(BaseModel):
    tool: str
    source_system: str
    retrieved_at: datetime


class FulfillmentQuoteResult(BaseModel):
    quote_id: uuid.UUID | None = Field(
        description="Null when the verdict is NOT_FEASIBLE (nothing to quote)."
    )
    verdict: Verdict
    reasons: list[Reason]
    sku: str
    product_code: str
    quantity: int
    decoration_method_code: str
    imprint_colors: int
    locations: int
    destination_postal_code: str
    required_business_days: int
    business_date: date
    production_start_date: date
    production_business_days: int
    ship_date: date
    deadline_date: date
    inventory: InventorySummary
    shipments: list[ShipmentPlan]
    pricing: PricingLines
    freight_total: Decimal | None
    grand_total: Decimal | None
    currency: str
    expires_at: datetime | None
    is_binding: bool = Field(default=False, description="Always false: an estimate for a customer quote.")
    assumptions: list[str]
    sources: list[SourceRef]
    evidence_sha256: str
    computed_at: datetime
