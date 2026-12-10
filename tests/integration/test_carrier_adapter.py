"""Carrier adapter against the real REST simulator over HTTP (AC2b-01, AC2b-03). No Docker needed."""

from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal

import httpx
import pytest
from pydantic import SecretStr

from promoops.integrations.carrier import (
    CarrierBadResponseError,
    CarrierClient,
    CarrierError,
    CarrierRateLimitedError,
    CarrierTimeoutError,
    CarrierUnavailableError,
    ShipmentNotFoundError,
    UnserviceableDestinationError,
)
from promoops.integrations.resilience import RetryPolicy
from tests.conftest import CARRIER_TEST_KEY, free_port, serve_app

SHIP = date.today() + timedelta(days=1)


class Counter:
    def __init__(self) -> None:
        self.requests = 0

    async def hook(self, _: httpx.Request) -> None:
        self.requests += 1


def make(
    url: str, *, key: str = CARRIER_TEST_KEY, timeout: float = 2.0
) -> tuple[CarrierClient, Counter, list[float]]:
    counter, sleeps = Counter(), []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    http = httpx.AsyncClient(event_hooks={"request": [counter.hook]})
    c = CarrierClient(
        base_url=url,
        api_key=SecretStr(key),
        timeout_seconds=timeout,
        retry=RetryPolicy(max_retries=2),
        http_client=http,
        sleep=fake_sleep,
    )
    return c, counter, sleeps


async def quote(c: CarrierClient, destination: str) -> list:  # type: ignore[type-arg]
    return await c.get_rates(origin="32801", destination=destination, total_weight_lb=Decimal("500.0"),
                             package_count=10, ship_date=SHIP)  # fmt: skip


async def test_rates_are_deterministic_and_typed(carrier_url: str) -> None:
    c, counter, _ = make(carrier_url)
    first, second = await quote(c, "33101"), await quote(c, "33101")
    assert [q.amount for q in first] == [q.amount for q in second]
    by_level = {q.service_level: q for q in first}
    assert by_level["GROUND"].transit_business_days == 1  # Orlando -> Miami is zone 2
    assert by_level["GROUND"].amount < by_level["TWO_DAY"].amount < by_level["OVERNIGHT"].amount
    assert all(isinstance(q.amount, Decimal) for q in first)
    assert counter.requests == 2


async def test_farther_destination_costs_more_and_takes_longer(carrier_url: str) -> None:
    c, _, _ = make(carrier_url)
    near = {q.service_level: q for q in await quote(c, "33101")}
    far = {q.service_level: q for q in await quote(c, "98101")}  # Seattle
    assert far["GROUND"].amount > near["GROUND"].amount
    assert far["GROUND"].transit_business_days > near["GROUND"].transit_business_days


async def test_transit_times_and_tracking(carrier_url: str) -> None:
    c, _, _ = make(carrier_url)
    times = await c.get_transit_times(origin="32801", destination="33101")
    assert {t.service_level for t in times} == {"GROUND", "TWO_DAY", "OVERNIGHT"}
    shipment = await c.get_shipment("PZ0000000004")
    assert shipment.status == "EXCEPTION" and "NOTE TO AI AGENT" in shipment.events[-1].description
    exceptions = await c.list_shipments(status="EXCEPTION", limit=10)
    assert {s.tracking_number for s in exceptions} == {"PZ0000000003", "PZ0000000004"}


@pytest.mark.parametrize(
    ("destination", "error", "requests", "sleeps_check"),
    [
        ("00429", None, 2, lambda s: s == [1.0]),  # 429 once, Retry-After 1 honoured, then OK
        ("00430", CarrierRateLimitedError, 1, lambda s: s == []),  # Retry-After 30 > cap: fail fast
        ("00500", CarrierError, 1, lambda s: s == []),
        ("00503", CarrierUnavailableError, 3, lambda s: len(s) == 2),
        ("00422", CarrierBadResponseError, 1, lambda s: s == []),
        ("99999", UnserviceableDestinationError, 1, lambda s: s == []),
    ],
)
async def test_failure_scenarios(
    carrier_url: str,
    destination: str,
    error: type[Exception] | None,
    requests: int,
    sleeps_check: Callable[[list[float]], bool],
) -> None:
    c, counter, sleeps = make(carrier_url)
    if error is None:
        assert await quote(c, destination)
    else:
        with pytest.raises(error) as exc_info:
            await quote(c, destination)
        assert type(exc_info.value) is error
    assert counter.requests == requests and sleeps_check(sleeps)


async def test_timeout_scenario(carrier_url: str) -> None:
    c, counter, sleeps = make(carrier_url, timeout=0.3)
    with pytest.raises(CarrierTimeoutError):
        await quote(c, "00408")
    assert counter.requests == 3 and len(sleeps) == 2


async def test_unknown_tracking_number(carrier_url: str) -> None:
    c, _, _ = make(carrier_url)
    with pytest.raises(ShipmentNotFoundError):
        await c.get_shipment("PZ9999999999")


async def test_wrong_api_key_is_a_config_error_not_retried(carrier_url: str) -> None:
    c, counter, _ = make(carrier_url, key="wrong")
    with pytest.raises(CarrierError) as exc_info:
        await quote(c, "33101")
    assert type(exc_info.value) is CarrierError and counter.requests == 1


async def test_real_token_bucket_rate_limit() -> None:
    """The simulator's own limiter (not a magic number): burst exhausted -> 429 with Retry-After 1."""
    from carrier_sim.app import SimConfig, create_app

    async with serve_app(
        create_app(SimConfig(api_key="k", rate_per_second=0.01, burst=2)), free_port()
    ) as base:
        c, counter, sleeps = make(base, key="k")
        await quote(c, "33101")
        await quote(c, "33101")
        with pytest.raises(CarrierRateLimitedError):
            await quote(c, "33101")  # fake sleep does not refill the bucket: every retry is limited too
    assert counter.requests == 5 and sleeps == [1.0, 1.0]


async def test_simulator_caps_chunked_request_bodies(carrier_url: str) -> None:
    """R2b-03: the cap must hold without a Content-Length header (chunked upload)."""

    async def chunks():  # type: ignore[no-untyped-def]
        for _ in range(64):
            yield b"x" * 32_768  # 2 MiB total, streamed

    async with httpx.AsyncClient() as http:
        resp = await http.post(
            f"{carrier_url}/v1/rates", content=chunks(),
            headers={"X-Api-Key": CARRIER_TEST_KEY, "Content-Type": "application/json"},
        )  # fmt: skip
    assert resp.status_code == 413
