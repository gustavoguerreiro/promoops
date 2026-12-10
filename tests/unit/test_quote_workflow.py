"""AC3-02: deterministic fulfillment quote (domain rules + workflow over fake MCP results)."""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

from promoops.logistics.calendar import BusinessCalendar
from promoops.logistics.schemas import ShippingQuoteView
from promoops.quoting.domain import (
    CarrierQuoteExpiredError,
    QuoteEvidenceMismatchError,
    ShipmentTooLargeError,
    evidence_digest,
    plan_consignments,
    plan_schedule,
    select_service,
)
from promoops.quoting.schemas import FulfillmentQuoteRequest
from promoops.quoting.service import FulfillmentQuoteWorkflow, QuoteDependencyError
from tests.agent_fakes import (
    NOW,
    FakeInvoker,
    MemoryQuoteStore,
    availability_result,
    details_result,
    fail,
    ok,
    price_result,
    shipping_result,
)

D = Decimal
CAL = BusinessCalendar()
BD = date(2026, 12, 10)


def req(**overrides: Any) -> FulfillmentQuoteRequest:
    base: dict[str, Any] = {"sku": "WB-100-BLUE", "quantity": 2000, "decoration_method_code": "SP",
                            "destination_postal_code": "33101", "required_business_days": 10}  # fmt: skip
    return FulfillmentQuoteRequest(**{**base, **overrides})


def workflow(invoker: FakeInvoker, store: MemoryQuoteStore | None = None,
             calendar: BusinessCalendar = CAL, now: datetime = NOW) -> FulfillmentQuoteWorkflow:  # fmt: skip
    return FulfillmentQuoteWorkflow(
        invoker, store or MemoryQuoteStore(), calendar=calendar, clock=lambda: now
    )


# ------------------------------------------------------------------------------------------- domain


def test_schedule_counts_business_days_from_today() -> None:
    s = plan_schedule(date(2026, 12, 10), CAL, production_business_days=5, required_business_days=10)
    assert (s.production_start, s.ship_date, s.deadline) == (
        date(2026, 12, 10),
        date(2026, 12, 17),
        date(2026, 12, 24),
    )
    assert not s.production_exceeds_deadline


def test_schedule_on_a_weekend_starts_monday_and_skips_holidays() -> None:
    cal = BusinessCalendar.with_holidays([date(2026, 12, 25)])
    s = plan_schedule(
        date(2026, 12, 12), cal, production_business_days=5, required_business_days=10
    )  # Saturday
    assert s.production_start == date(2026, 12, 14)
    assert s.ship_date == date(2026, 12, 21)
    assert s.deadline == date(2026, 12, 29)  # 25th is a holiday


def test_production_longer_than_deadline_is_flagged() -> None:
    assert plan_schedule(date(2026, 12, 10), CAL, production_business_days=8,
                         required_business_days=5).production_exceeds_deadline  # fmt: skip


@pytest.mark.parametrize(("qty", "cartons", "weight"), [(24, 1, "22.0"), (25, 2, "44.0"), (1500, 63, "1386.0"),
                                                          (500, 21, "462.0")])  # fmt: skip
def test_consignments_round_cartons_up(qty: int, cartons: int, weight: str) -> None:
    [c] = plan_consignments([("ORL-01", qty)], units_per_carton=24, carton_weight_lb=D("22.0"))
    assert (c.cartons, c.total_weight_lb) == (cartons, D(weight))


def test_consignment_beyond_carrier_limits_needs_manual_planning() -> None:
    with pytest.raises(ShipmentTooLargeError):
        plan_consignments([("ORL-01", 24 * 501)], units_per_carton=24, carton_weight_lb=D("1.0"))
    with pytest.raises(ShipmentTooLargeError):
        plan_consignments([("ORL-01", 24 * 200)], units_per_carton=24, carton_weight_lb=D("100.1"))


def _q(level: str, amount: str, delivery: date) -> ShippingQuoteView:
    return ShippingQuoteView(service_level=level, amount=D(amount), currency="USD", transit_business_days=1,  # type: ignore[arg-type]
                             ship_date=date(2026, 12, 17), estimated_delivery_date=delivery,
                             quote_expires_at=datetime(2026, 12, 11, tzinfo=UTC))  # fmt: skip


def test_select_cheapest_on_time_else_fastest() -> None:
    quotes = [_q("GROUND", "100", date(2026, 12, 23)), _q("TWO_DAY", "300", date(2026, 12, 21)),
              _q("OVERNIGHT", "900", date(2026, 12, 18))]  # fmt: skip
    assert select_service(quotes, date(2026, 12, 24), NOW) == (quotes[0], True)
    assert select_service(quotes, date(2026, 12, 22), NOW) == (quotes[1], True)
    assert select_service(quotes, date(2026, 12, 17), NOW) == (quotes[2], False)
    with pytest.raises(QuoteEvidenceMismatchError):
        select_service([], date(2026, 12, 24), NOW)


def test_evidence_digest_is_canonical() -> None:
    a = evidence_digest(req(), [{"tool": "x", "result": {"b": 1, "a": 2}}], BD)
    b = evidence_digest(req(), [{"result": {"a": 2, "b": 1}, "tool": "x"}], BD)
    assert a == b and len(a) == 64
    assert evidence_digest(req(quantity=2001), [{"tool": "x", "result": {"a": 2, "b": 1}}], BD) != a
    # The business date is part of the digest (review R3-12).
    assert evidence_digest(req(), [{"tool": "x", "result": {"a": 2, "b": 1}}], date(2026, 12, 11)) != a


# ------------------------------------------------------------------------------------------- workflow


async def test_primary_scenario_is_feasible_with_split_freight() -> None:
    invoker, store = FakeInvoker(), MemoryQuoteStore()
    q = await workflow(invoker, store).prepare(req())
    assert q.verdict == "FEASIBLE" and q.reasons == []
    assert (q.ship_date, q.deadline_date) == (date(2026, 12, 17), date(2026, 12, 24))
    assert [(s.origin_warehouse_code, s.quantity, s.cartons, s.total_weight_lb, s.service_level, s.freight_amount)
            for s in q.shipments] == [("ORL-01", 1500, 63, D("1386.0"), "GROUND", D("562.00")),
                                      ("TPA-01", 500, 21, D("462.0"), "GROUND", D("210.00"))]  # fmt: skip
    assert (q.pricing.merchandise_total, q.freight_total, q.grand_total) == (
        D("10250.00"),
        D("772.00"),
        D("11022.00"),
    )
    assert q.quote_id is not None and q.is_binding is False
    assert q.expires_at == datetime(2026, 12, 11, 15, 0, tzinfo=UTC)  # earliest carrier expiry < 72 h
    # Freight was requested for the planned consignment, from the production end date.
    ship_calls = [a for s, t, a in invoker.calls if t == "calculate_shipping_cost"]
    assert ship_calls[0] == {"origin_warehouse_code": "ORL-01", "destination_postal_code": "33101",
                             "total_weight_lb": "1386.0", "package_count": 63, "ship_date": "2026-12-17"}  # fmt: skip
    [(saved, evidence, _)] = store.saved
    assert saved.quote_id == q.quote_id
    assert [e["tool"] for e in evidence] == ["catalog.price_product", "catalog.get_product_details",
                                             "inventory.check_stock_availability",
                                             "logistics.calculate_shipping_cost", "logistics.calculate_shipping_cost"]  # fmt: skip
    assert evidence_digest(req(), evidence, BD) == q.evidence_sha256


async def test_same_inputs_same_digest() -> None:
    first = await workflow(FakeInvoker()).prepare(req())
    second = await workflow(FakeInvoker()).prepare(req())
    assert first.evidence_sha256 == second.evidence_sha256 and first.quote_id != second.quote_id


async def test_stale_inventory_and_zero_slack_are_risks() -> None:
    inv = FakeInvoker()
    inv.handlers[("inventory", "check_stock_availability")] = lambda a: ok(availability_result(stale=True))
    # GROUND from ORL-01 takes 5 business days: delivers exactly on the deadline.
    inv.handlers[("logistics", "calculate_shipping_cost")] = lambda a: ok(shipping_result(a, ground_days=5))
    q = await workflow(inv).prepare(req())
    assert q.verdict == "AT_RISK" and q.reasons == ["STALE_INVENTORY_DATA", "NO_SCHEDULE_SLACK"]
    assert q.quote_id is not None


@pytest.mark.parametrize(("status", "reason"), [("INSUFFICIENT_STOCK", "INSUFFICIENT_STOCK"),
                                                ("REQUIRES_SAFETY_STOCK", "REQUIRES_SAFETY_STOCK")])  # fmt: skip
async def test_not_enough_stock_is_not_feasible_and_not_stored(status: str, reason: str) -> None:
    inv, store = FakeInvoker(), MemoryQuoteStore()
    inv.handlers[("inventory", "check_stock_availability")] = lambda a: ok(availability_result(status=status))
    q = await workflow(inv, store).prepare(req())
    assert (q.verdict, q.reasons, q.quote_id, q.grand_total, q.shipments) == (
        "NOT_FEASIBLE",
        [reason],
        None,
        None,
        [],
    )
    assert store.saved == []
    assert not any(t == "calculate_shipping_cost" for _, t, _ in inv.calls)


async def test_deadline_missed_when_no_service_arrives_in_time() -> None:
    inv = FakeInvoker()
    inv.handlers[("logistics", "calculate_shipping_cost")] = lambda a: ok(shipping_result(a))
    q = await workflow(inv).prepare(req(required_business_days=5))  # production alone takes 5
    assert q.verdict == "NOT_FEASIBLE" and q.reasons == ["DEADLINE_MISSED"]
    assert not any(s.meets_deadline for s in q.shipments)
    # Fastest service; on equal delivery dates the cheaper one (TPA-01 GROUND is also 1 day).
    assert [s.service_level for s in q.shipments] == ["OVERNIGHT", "GROUND"]
    assert q.grand_total is not None and q.quote_id is None  # figures shown, nothing to act on


async def test_production_exceeding_deadline_skips_freight() -> None:
    inv = FakeInvoker()
    q = await workflow(inv).prepare(req(required_business_days=3))
    assert q.reasons == ["PRODUCTION_EXCEEDS_DEADLINE"] and q.shipments == []


async def test_dependency_failure_surfaces_upstream_code() -> None:
    inv = FakeInvoker()
    inv.handlers[("logistics", "calculate_shipping_cost")] = lambda a: fail("CARRIER_UNAVAILABLE", "down")
    with pytest.raises(QuoteDependencyError) as exc:
        await workflow(inv).prepare(req())
    assert exc.value.upstream_code == "CARRIER_UNAVAILABLE" and exc.value.code == "QUOTE_DEPENDENCY_FAILED"


@pytest.mark.parametrize("tamper", [
    lambda h: h.__setitem__(("catalog", "price_product"), lambda a: ok(price_result(quantity=1999))),
    lambda h: h.__setitem__(("catalog", "get_product_details"), lambda a: ok(details_result(sku="WB-100-BLK"))),
    lambda h: h.__setitem__(("inventory", "check_stock_availability"),
                            lambda a: ok(availability_result(allocation=(("ORL-01", 1500),)))),
    lambda h: h.__setitem__(("logistics", "calculate_shipping_cost"),
                            lambda a: ok(shipping_result({**a, "package_count": 1}))),
    lambda h: h.__setitem__(("logistics", "calculate_shipping_cost"),
                            lambda a: ok(shipping_result(a, ship_date_override=date(2026, 12, 18)))),
    lambda h: h.__setitem__(("catalog", "price_product"), lambda a: ok({"sku": a["sku"]})),
    # Freight for another destination, or in another currency (review R3-09).
    lambda h: h.__setitem__(("logistics", "calculate_shipping_cost"),
                            lambda a: ok(shipping_result({**a, "destination_postal_code": "10001"}))),
    lambda h: h.__setitem__(("logistics", "calculate_shipping_cost"),
                            lambda a: ok({**shipping_result(a), "quotes": [{**q, "currency": "EUR"}
                                                                           for q in shipping_result(a)["quotes"]]})),
])  # fmt: skip
async def test_evidence_that_does_not_match_the_question_is_rejected(tamper: Any) -> None:
    inv, store = FakeInvoker(), MemoryQuoteStore()
    tamper(inv.handlers)
    with pytest.raises(QuoteEvidenceMismatchError):
        await workflow(inv, store).prepare(req())
    assert store.saved == []


def test_request_rejects_model_supplied_figures() -> None:
    with pytest.raises(ValueError, match="unit_price"):
        FulfillmentQuoteRequest.model_validate({**req().model_dump(), "unit_price": "0.01"})


def test_expired_carrier_options_are_ignored_and_all_expired_is_an_error() -> None:
    """Review R3-07: a stale carrier rate must never be stored (the DB would also refuse the expiry)."""
    expired = _q("GROUND", "100", date(2026, 12, 23)).model_copy(update={"quote_expires_at": NOW})
    fresh = _q("TWO_DAY", "300", date(2026, 12, 21))
    assert select_service([expired, fresh], date(2026, 12, 24), NOW) == (fresh, True)
    with pytest.raises(CarrierQuoteExpiredError):
        select_service([expired], date(2026, 12, 24), NOW)


async def test_all_expired_carrier_rates_fail_the_quote_without_storing() -> None:
    inv, store = FakeInvoker(), MemoryQuoteStore()
    inv.handlers[("logistics", "calculate_shipping_cost")] = lambda a: ok(
        {
            **shipping_result(a),
            "quotes": [
                {**q, "quote_expires_at": "2026-12-10T14:00:00Z"} for q in shipping_result(a)["quotes"]
            ],
        }
    )
    with pytest.raises(CarrierQuoteExpiredError):
        await workflow(inv, store).prepare(req())
    assert store.saved == []


async def test_company_holidays_shift_the_deadline() -> None:
    """Review R3-03: with the shared holiday calendar, 11 business days from 2026-12-10 end on 12-28, not on
    Christmas Day."""
    from promoops.logistics.holidays import DEFAULT_BUSINESS_HOLIDAYS

    cal = BusinessCalendar.with_holidays(DEFAULT_BUSINESS_HOLIDAYS)
    q = await workflow(FakeInvoker(), calendar=cal).prepare(req(required_business_days=11))
    assert q.deadline_date == date(2026, 12, 28)
