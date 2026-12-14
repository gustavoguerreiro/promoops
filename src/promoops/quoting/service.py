"""Fulfillment quote workflow (spec 3 §5): fixed sequence of MCP calls, then the pure rules in domain.py.

Each step is a real MCP call made with that server's own token, so the servers enforce authorization and
record their own audit rows. The workflow decides *which* calls to make; the model only supplies inputs.
"""

import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ValidationError

from promoops.catalog.schemas import PriceBreakdownResult, ProductDetailsResult
from promoops.errors import DomainError
from promoops.inventory.schemas import StockAvailabilityResult
from promoops.logistics.calendar import BusinessCalendar
from promoops.logistics.schemas import ShippingCostResult
from promoops.quoting.domain import (
    QuoteEvidenceMismatchError,
    check_availability,
    check_details,
    check_price,
    check_shipping,
    decide,
    evidence_digest,
    inventory_summary,
    money,
    plan_consignments,
    plan_schedule,
    pricing_lines,
    quote_expiry,
    select_service,
    shipment_plan,
)
from promoops.quoting.schemas import FulfillmentQuoteRequest, FulfillmentQuoteResult, ShipmentPlan, SourceRef
from promoops.tool_outcome import ToolOutcome


class ToolInvoker(Protocol):
    async def invoke(self, server: str, tool: str, arguments: Mapping[str, Any]) -> ToolOutcome: ...


class QuoteStore(Protocol):
    async def save(
        self, quote: FulfillmentQuoteResult, *, evidence: list[dict[str, Any]], run_id: uuid.UUID | None
    ) -> None: ...


class QuoteDependencyError(DomainError):
    """A step's MCP tool failed; `upstream_code` is that tool's stable error code."""

    code = "QUOTE_DEPENDENCY_FAILED"
    audit_outcome = "upstream_error"

    def __init__(self, message: str, *, upstream_code: str) -> None:
        super().__init__(message)
        self.upstream_code = upstream_code


def _utcnow() -> datetime:
    return datetime.now(UTC)


class FulfillmentQuoteWorkflow:
    def __init__(
        self,
        invoker: ToolInvoker,
        store: QuoteStore,
        *,
        calendar: BusinessCalendar,
        business_time_zone: str = "America/New_York",
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._invoker = invoker
        self._store = store
        self._calendar = calendar
        self._tz = ZoneInfo(business_time_zone)
        self._clock = clock

    async def _call[M: BaseModel](
        self,
        evidence: list[dict[str, Any]],
        sources: list[SourceRef],
        model: type[M],
        server: str,
        tool: str,
        arguments: dict[str, Any],
    ) -> M:
        outcome = await self._invoker.invoke(server, tool, arguments)
        if not outcome.ok or outcome.data is None:
            code = outcome.error_code or "UNKNOWN_ERROR"
            raise QuoteDependencyError(
                f"{server}.{tool} failed with {code}: {outcome.message}", upstream_code=code
            )
        try:
            parsed = model.model_validate(outcome.data)
        except ValidationError as exc:
            # Our own contract, validated client-side too (like the typed inventory client).
            raise QuoteEvidenceMismatchError(f"{server}.{tool} returned an unexpected shape.") from exc
        evidence.append({"tool": f"{server}.{tool}", "arguments": arguments, "result": dict(outcome.data)})
        system, retrieved = getattr(parsed, "source_system", None), getattr(parsed, "retrieved_at", None)
        if isinstance(system, str) and isinstance(retrieved, datetime):
            sources.append(SourceRef(tool=f"{server}.{tool}", source_system=system, retrieved_at=retrieved))
        return parsed

    async def prepare(
        self, request: FulfillmentQuoteRequest, *, run_id: uuid.UUID | None = None
    ) -> FulfillmentQuoteResult:
        now = self._clock()
        today = now.astimezone(self._tz).date()
        evidence: list[dict[str, Any]] = []
        sources: list[SourceRef] = []

        price = await self._call(evidence, sources, PriceBreakdownResult, "catalog", "price_product", {
            "sku": request.sku,
            "quantity": request.quantity,
            "decoration_method_code": request.decoration_method_code,
            "imprint_colors": request.imprint_colors,
            "locations": request.locations,
        })  # fmt: skip
        check_price(price, request)
        details = await self._call(evidence, sources, ProductDetailsResult, "catalog", "get_product_details",
                                   {"product_code": price.product_code})  # fmt: skip
        check_details(details, price)
        availability = await self._call(evidence, sources, StockAvailabilityResult, "inventory",
                                        "check_stock_availability",
                                        {"sku": request.sku, "quantity": request.quantity,
                                         "allow_split_shipment": True})  # fmt: skip
        check_availability(availability, request)

        schedule = plan_schedule(
            today,
            self._calendar,
            production_business_days=price.production_business_days,
            required_business_days=request.required_business_days,
        )
        shipments: list[ShipmentPlan] = []
        if availability.can_fulfill and not schedule.production_exceeds_deadline:
            consignments = plan_consignments(
                [(a.warehouse_code, a.quantity) for a in availability.allocation_plan],
                units_per_carton=details.shipping.units_per_carton,
                carton_weight_lb=details.shipping.carton_weight_lb,
            )
            # Sequential on purpose: evidence order (and so the digest) is deterministic.
            for c in consignments:
                shipping = await self._call(evidence, sources, ShippingCostResult, "logistics",
                                            "calculate_shipping_cost", {
                    "origin_warehouse_code": c.origin_warehouse_code,
                    "destination_postal_code": request.destination_postal_code,
                    "total_weight_lb": str(c.total_weight_lb),
                    "package_count": c.cartons,
                    "ship_date": schedule.ship_date.isoformat(),
                })  # fmt: skip
                check_shipping(shipping, c, request, schedule.ship_date)
                chosen, meets = select_service(shipping.quotes, schedule.deadline, now)
                shipments.append(shipment_plan(c, chosen, meets, schedule.deadline, self._calendar))
            if any(s.currency != price.currency for s in shipments):
                raise QuoteEvidenceMismatchError(
                    "Freight and merchandise are quoted in different currencies."
                )

        verdict, reasons = decide(availability, schedule, shipments)
        freight = money(sum((s.freight_amount for s in shipments), Decimal(0))) if shipments else None
        grand = money(price.grand_total + freight) if freight is not None else None
        feasible = verdict != "NOT_FEASIBLE"
        result = FulfillmentQuoteResult(
            quote_id=uuid.uuid4() if feasible else None,
            verdict=verdict,
            reasons=reasons,
            sku=request.sku,
            product_code=price.product_code,
            quantity=request.quantity,
            decoration_method_code=request.decoration_method_code,
            imprint_colors=request.imprint_colors,
            locations=request.locations,
            destination_postal_code=request.destination_postal_code,
            required_business_days=request.required_business_days,
            business_date=schedule.business_date,
            production_start_date=schedule.production_start,
            production_business_days=price.production_business_days,
            ship_date=schedule.ship_date,
            deadline_date=schedule.deadline,
            inventory=inventory_summary(availability),
            shipments=shipments,
            pricing=pricing_lines(price),
            freight_total=freight,
            grand_total=grand,
            currency=price.currency,
            expires_at=quote_expiry(now, shipments) if feasible else None,
            assumptions=self._assumptions(schedule.production_start, details, evidence),
            sources=sources,
            evidence_sha256=evidence_digest(request, evidence, schedule.business_date),
            computed_at=now,
        )
        if feasible:
            await self._store.save(result, evidence=evidence, run_id=run_id)
        return result

    @staticmethod
    def _assumptions(start: date, details: ProductDetailsResult, evidence: list[dict[str, Any]]) -> list[str]:
        out = [
            f"Production starts {start} (first business day on or after today) and assumes the artwork is "
            "approved today.",
            f"Freight is quoted on full cartons: {details.shipping.units_per_carton} units per carton at "
            f"{details.shipping.carton_weight_lb} lb each.",
            "Business days are Monday to Friday, excluding configured holidays (America/New_York).",
            "This is a non-binding estimate; carrier rates and stock can change before an order is placed.",
        ]
        for item in evidence:
            if item["tool"] == "logistics.calculate_shipping_cost":
                out.extend(a for a in item["result"].get("assumptions", []) if isinstance(a, str))
        return list(dict.fromkeys(out))  # de-duplicated, order kept
