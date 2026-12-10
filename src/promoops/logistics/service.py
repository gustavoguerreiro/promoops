"""Logistics application service: carrier data + our warehouse master data + our business calendar."""

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops.db.models import Warehouse
from promoops.errors import InvalidArgumentError
from promoops.integrations.carrier import CarrierClient, CarrierEvent, CarrierShipment
from promoops.inventory.service import UnknownWarehouseError
from promoops.logistics.calendar import BusinessCalendar
from promoops.logistics.schemas import (
    DeliveryEstimateResult,
    ServiceLevel,
    ShipmentEventView,
    ShipmentExceptionsResult,
    ShipmentExceptionView,
    ShipmentView,
    ShippingCostResult,
    ShippingQuoteView,
)

SOURCE_SYSTEM = "parcelzen-carrier-rest"
MAX_SHIP_DATE_AHEAD_DAYS = 60


def _utcnow() -> datetime:
    return datetime.now(UTC)


class LogisticsService:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        carrier: CarrierClient,
        *,
        calendar: BusinessCalendar,
        business_time_zone: str = "America/New_York",
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._session_factory = session_factory
        self._carrier = carrier
        self._calendar = calendar
        self._tz = ZoneInfo(business_time_zone)
        self._clock = clock

    def _today(self) -> date:
        return self._clock().astimezone(self._tz).date()

    async def _origin_postal_code(self, warehouse_code: str) -> str:
        # The origin comes from our master data, never from the caller (spec 2b, FR-2b-6).
        async with self._session_factory() as session:
            postal = (
                await session.execute(
                    select(Warehouse.postal_code).where(
                        Warehouse.code == warehouse_code, Warehouse.is_active.is_(True)
                    )
                )
            ).scalar_one_or_none()
        if postal is None:
            raise UnknownWarehouseError(f"Unknown or inactive warehouse code: {warehouse_code}.")
        return postal

    def _effective_ship_date(self, requested: date | None) -> tuple[date, list[str]]:
        today = self._today()
        if requested is not None and not today <= requested <= today + timedelta(
            days=MAX_SHIP_DATE_AHEAD_DAYS
        ):
            raise InvalidArgumentError(
                f"ship_date must be between {today} and {MAX_SHIP_DATE_AHEAD_DAYS} days ahead."
            )
        wanted = requested or today
        effective = self._calendar.next_business_day_on_or_after(wanted)
        notes = []
        if effective != wanted:
            notes.append(f"{wanted} is not a business day; shipping on {effective}.")
        notes.append("Delivery dates count business days (Mon-Fri, excluding configured holidays).")
        return effective, notes

    async def calculate_shipping_cost(
        self,
        *,
        origin_warehouse_code: str,
        destination_postal_code: str,
        total_weight_lb: Decimal,
        package_count: int,
        ship_date: date | None,
    ) -> ShippingCostResult:
        origin = await self._origin_postal_code(origin_warehouse_code)
        effective, notes = self._effective_ship_date(ship_date)
        quotes = await self._carrier.get_rates(
            origin=origin,
            destination=destination_postal_code,
            total_weight_lb=total_weight_lb,
            package_count=package_count,
            ship_date=effective,
        )
        views = sorted(
            (
                ShippingQuoteView(
                    service_level=q.service_level,
                    amount=q.amount,
                    currency=q.currency,
                    transit_business_days=q.transit_business_days,
                    ship_date=effective,
                    estimated_delivery_date=self._calendar.add_business_days(
                        effective, q.transit_business_days
                    ),
                    quote_expires_at=q.expires_at.astimezone(UTC),
                )
                for q in quotes
            ),
            key=lambda v: (v.amount, v.transit_business_days),
        )
        return ShippingCostResult(
            origin_warehouse_code=origin_warehouse_code,
            origin_postal_code=origin,
            destination_postal_code=destination_postal_code,
            total_weight_lb=total_weight_lb,
            package_count=package_count,
            quotes=views,
            assumptions=[*notes, "Quotes are carrier estimates and expire at quote_expires_at."],
            source_system=SOURCE_SYSTEM,
            retrieved_at=self._clock(),
        )

    async def estimate_delivery_date(
        self,
        *,
        origin_warehouse_code: str,
        destination_postal_code: str,
        service_level: ServiceLevel,
        ship_date: date | None,
    ) -> DeliveryEstimateResult:
        origin = await self._origin_postal_code(origin_warehouse_code)
        effective, notes = self._effective_ship_date(ship_date)
        times = await self._carrier.get_transit_times(origin=origin, destination=destination_postal_code)
        match = next((t for t in times if t.service_level == service_level), None)
        if match is None:
            raise InvalidArgumentError(f"The carrier offers no {service_level} service on this lane.")
        return DeliveryEstimateResult(
            origin_warehouse_code=origin_warehouse_code,
            destination_postal_code=destination_postal_code,
            service_level=service_level,
            ship_date=effective,
            transit_business_days=match.transit_business_days,
            estimated_delivery_date=self._calendar.add_business_days(effective, match.transit_business_days),
            assumptions=notes,
            source_system=SOURCE_SYSTEM,
            retrieved_at=self._clock(),
        )

    @staticmethod
    def _lateness(shipment: CarrierShipment, today: date) -> tuple[bool, int]:
        # Calendar days, like order delays: a promise for Friday is missed on Saturday (review R2b-04).
        # Delivered shipments are never reported late here (the carrier contract has no delivery timestamp).
        if shipment.status == "DELIVERED" or shipment.promised_delivery_date >= today:
            return False, 0
        return True, (today - shipment.promised_delivery_date).days

    async def track_shipment(self, tracking_number: str) -> ShipmentView:
        s = await self._carrier.get_shipment(tracking_number)
        today = self._today()
        late, days = self._lateness(s, today)
        events = [_event(e) for e in sorted(s.events, key=lambda e: e.occurred_at, reverse=True)]
        return ShipmentView(
            tracking_number=s.tracking_number,
            status=s.status,
            service_level=s.service_level,
            origin_postal_code=s.origin_postal_code,
            destination_postal_code=s.destination_postal_code,
            promised_delivery_date=s.promised_delivery_date,
            is_late=late,
            days_late=days,
            exception_reason=s.exception_reason,
            last_event=events[0] if events else None,
            events=events,
            as_of_business_date=today,
            source_system=SOURCE_SYSTEM,
            retrieved_at=self._clock(),
        )

    async def list_shipment_exceptions(self, limit: int) -> ShipmentExceptionsResult:
        today = self._today()
        rows = await self._carrier.list_shipments(status="EXCEPTION", limit=limit)
        views = []
        for s in rows[:limit]:
            late, _ = self._lateness(s, today)
            last = max(s.events, key=lambda e: e.occurred_at, default=None)
            views.append(
                ShipmentExceptionView(
                    tracking_number=s.tracking_number,
                    exception_reason=s.exception_reason,
                    promised_delivery_date=s.promised_delivery_date,
                    is_late=late,
                    last_event=_event(last) if last else None,
                )
            )
        return ShipmentExceptionsResult(
            shipments=views,
            as_of_business_date=today,
            source_system=SOURCE_SYSTEM,
            retrieved_at=self._clock(),
        )


def _event(e: CarrierEvent) -> ShipmentEventView:
    return ShipmentEventView(
        occurred_at=e.occurred_at.astimezone(UTC), code=e.code, location=e.location, description=e.description
    )
