"""The zeep adapter against the real SOAP simulator over HTTP (AC2a-01, -02, -05, -06).

Requests are counted with an httpx event hook so retry behaviour is asserted, not assumed.
"""

import random
import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from pydantic import SecretStr

from promoops.integrations.legacy_erp import (
    ErpBadResponseError,
    ErpError,
    ErpTimeoutError,
    ErpUnavailableError,
    LegacyErpClient,
)
from promoops.integrations.resilience import RetryPolicy
from promoops.orders.domain import Lifecycle, OrderNotFoundError
from tests.conftest import ERP_TEST_PASSWORD, ERP_TEST_USER, ERP_WSDL, REPO_ROOT, free_port

pytestmark = pytest.mark.docker

TZ = ZoneInfo("America/New_York")


class Counter:
    def __init__(self) -> None:
        self.requests = 0

    async def hook(self, _: httpx.Request) -> None:
        self.requests += 1


def make_client(
    url: str, counter: Counter, *, password: str = ERP_TEST_PASSWORD, timeout: float = 3.0
) -> tuple[LegacyErpClient, list[float]]:
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    http = httpx.AsyncClient(timeout=timeout, event_hooks={"request": [counter.hook]})
    client = LegacyErpClient(
        wsdl_path=ERP_WSDL,
        endpoint_url=url,
        username=ERP_TEST_USER,
        password=SecretStr(password),
        timeout_seconds=timeout,
        retry=RetryPolicy(max_retries=2),
        http_client=http,
        sleep=fake_sleep,
        rng=random.Random(7),
    )
    return client, sleeps


@pytest.fixture
async def erp(erp_url: str) -> tuple[LegacyErpClient, Counter]:
    counter = Counter()
    client, _ = make_client(erp_url, counter)
    return client, counter


# ------------------------------------------------------------------------------------------ wire


async def test_wsdl_is_served_and_matches_contract(erp_url: str) -> None:
    async with httpx.AsyncClient() as http:
        resp = await http.get(erp_url, params={"wsdl": ""})
    assert resp.status_code == 200
    assert resp.content == ERP_WSDL.read_bytes()


async def test_xxe_request_rejected_by_simulator(erp_url: str) -> None:
    body = (
        '<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
        '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>'
        '<GetOrderStatusRequest xmlns="urn:promoops:legacy-erp:orders:v1"><wsVersion>1.0.0</wsVersion>'
        "<id>&x;</id><password>p</password><queryType>1</queryType><referenceNumber>10245</referenceNumber>"
        "</GetOrderStatusRequest></soap:Body></soap:Envelope>"
    )
    async with httpx.AsyncClient() as http:
        resp = await http.post(erp_url, content=body, headers={"Content-Type": "text/xml"})
    assert resp.status_code == 500
    assert "soap:Client" in resp.text and "root:" not in resp.text


# ------------------------------------------------------------------------------------- mapping


async def test_order_status_mapping(erp: tuple[LegacyErpClient, Counter]) -> None:
    client, counter = erp
    record = await client.get_order_status("PO-10245")
    assert record.purchase_order_number == "PO-10245"  # prefix restored
    (fo,) = record.factory_orders
    assert (fo.factory_order_number, fo.status_code, fo.lifecycle) == (
        "F0010245",
        60,
        Lifecycle.IN_PRODUCTION,
    )
    assert fo.erp_status_text == "IN PROD"
    today = datetime.now(TZ).date()
    assert fo.expected_ship_date == today + timedelta(days=3)
    # Local wall-clock time without zone -> aware UTC, about 20 minutes before seeding.
    assert fo.status_as_of.tzinfo is UTC
    assert timedelta(0) < datetime.now(UTC) - fo.status_as_of < timedelta(hours=2)
    assert counter.requests == 1


async def test_split_po_unknown_code_and_nil_dates(erp: tuple[LegacyErpClient, Counter]) -> None:
    client, _ = erp
    split = await client.get_order_status("PO-10246")
    assert [f.factory_order_number for f in split.factory_orders] == ["F0010246", "F0010247"]
    unknown = await client.get_order_status("PO-10251")
    assert unknown.factory_orders[0].lifecycle is Lifecycle.UNKNOWN
    assert unknown.factory_orders[0].erp_status_text is None
    nil_dates = await client.get_order_status("PO-10252")
    assert nil_dates.factory_orders[0].expected_ship_date is None
    assert nil_dates.factory_orders[0].expected_delivery_date is None


async def test_purchase_order_mapping(erp: tuple[LegacyErpClient, Counter]) -> None:
    client, _ = erp
    po = await client.get_purchase_order("PO-10245")
    assert (po.customer_number, po.customer_name, po.currency) == ("C1001", "BLUE HARBOR MARKETING", "USD")
    assert [(ln.erp_item_number, ln.quantity_ordered, ln.unit_price) for ln in po.lines] == [
        ("WB100BLUE", 2000, Decimal("4.8500")),
        ("SETUP", 1, Decimal("55.0000")),
    ]
    assert isinstance(po.order_date, date)


async def test_open_orders_pagination(erp: tuple[LegacyErpClient, Counter]) -> None:
    client, _ = erp
    page1, total = await client.get_open_orders_page(1, 10)
    pages = [page1] + [(await client.get_open_orders_page(n, 10))[0] for n in range(2, total + 1)]
    count = sum(len(p) for p in pages)
    # The seed has 38 open orders; tests that submit orders to the shared ERP add more, so the page
    # count is derived from what the ERP returns rather than fixed (order-independent).
    assert count >= 38 and total == -(-count // 10)
    assert all(len(p) == 10 for p in pages[:-1]) and 1 <= len(pages[-1]) <= 10
    # No order is repeated or skipped across page boundaries.
    assert len({(o.purchase_order_number, o.factory_order_number) for p in pages for o in p}) == count
    assert page1[0].purchase_order_number.startswith("PO-")


# -------------------------------------------------------------------------------- failure modes


async def test_unknown_po_is_not_found(erp: tuple[LegacyErpClient, Counter]) -> None:
    client, counter = erp
    with pytest.raises(OrderNotFoundError):
        await client.get_order_status("PO-55555")
    assert counter.requests == 1  # in-band errors are never retried


async def test_wrong_credentials_are_an_erp_error_without_detail(erp_url: str) -> None:
    counter = Counter()
    client, _ = make_client(erp_url, counter, password="wrong")
    with pytest.raises(ErpError) as exc_info:
        await client.get_order_status("PO-10245")
    assert type(exc_info.value) is ErpError
    assert "password" not in exc_info.value.message.lower()
    assert counter.requests == 1


@pytest.mark.parametrize(
    ("po", "error", "expected_requests"),
    [
        ("PO-99902", ErpBadResponseError, 1),  # malformed XML: not retried
        ("PO-99903", ErpError, 1),  # SOAP Server fault: not retried
        ("PO-99904", ErpBadResponseError, 1),  # DTD/XXE in response: refused, not retried
        ("PO-99905", ErpUnavailableError, 3),  # HTTP 503: retried twice, then gives up
    ],
)
async def test_failure_scenarios(
    erp_url: str, po: str, error: type[Exception], expected_requests: int
) -> None:
    counter = Counter()
    client, sleeps = make_client(erp_url, counter)
    with pytest.raises(error) as exc_info:
        await client.get_order_status(po)
    assert type(exc_info.value) is error
    assert counter.requests == expected_requests
    assert len(sleeps) == expected_requests - 1
    # Upstream content (e.g. the fault string or a file path) never reaches the error message.
    assert "ORA-" not in str(exc_info.value) and "passwd" not in str(exc_info.value)


async def test_transient_503_recovers_after_one_retry(erp_url: str) -> None:
    counter = Counter()
    client, sleeps = make_client(erp_url, counter)
    with pytest.raises(OrderNotFoundError):  # the flaky number has no data; reaching the ERP is the point
        await client.get_order_status("PO-99906")
    assert counter.requests == 2 and len(sleeps) == 1


async def test_timeout_is_retried_then_reported(erp_url: str) -> None:
    counter = Counter()
    client, sleeps = make_client(erp_url, counter, timeout=0.3)
    with pytest.raises(ErpTimeoutError):
        await client.get_order_status("PO-99901")
    assert counter.requests == 3 and len(sleeps) == 2


async def test_connection_refused_is_unavailable() -> None:
    counter = Counter()
    client, sleeps = make_client(f"http://127.0.0.1:{free_port()}/erp/OrderService", counter)
    with pytest.raises(ErpUnavailableError):
        await client.get_order_status("PO-10245")
    assert counter.requests == 3 and len(sleeps) == 2


def test_backoff_is_bounded_full_jitter() -> None:
    policy = RetryPolicy(max_retries=5, base_delay_seconds=0.2, max_delay_seconds=1.0)
    rng = random.Random(1)
    for attempt in range(6):
        for _ in range(50):
            assert 0 <= policy.delay(attempt, rng) <= min(1.0, 0.2 * 2**attempt)


def test_application_never_touches_the_legacy_database() -> None:
    """The ERP is reached only through its SOAP contract (spec 2a §8)."""
    legacy_tables = re.compile(r"\b(ORDHDR|ORDLIN|ORDSTH|CUSMST|STSMST)\b", re.IGNORECASE)
    offenders = [
        str(path.relative_to(REPO_ROOT))
        for path in (REPO_ROOT / "src" / "promoops").rglob("*.py")
        if legacy_tables.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def test_no_promoops_import_in_simulator() -> None:
    sim = Path(REPO_ROOT / "integrations" / "legacy-erp" / "src")
    offenders = [
        p.name for p in sim.rglob("*.py") if re.search(r"^\s*(from|import) promoops", p.read_text(), re.M)
    ]
    assert offenders == []


def _envelope(op_xml: str) -> str:
    return (
        '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>'
        f"{op_xml}</soap:Body></soap:Envelope>"
    )


def _status_request(user: str, password: str, query_type: int, reference: str) -> str:
    return _envelope(
        '<GetOrderStatusRequest xmlns="urn:promoops:legacy-erp:orders:v1"><wsVersion>1.0.0</wsVersion>'
        f"<id>{user}</id><password>{password}</password><queryType>{query_type}</queryType>"
        f"<referenceNumber>{reference}</referenceNumber></GetOrderStatusRequest>"
    )


async def test_non_ascii_credentials_get_inband_auth_error(erp_url: str) -> None:
    """Regression for R2a-06: previously a SOAP Server fault (TypeError in compare_digest)."""
    async with httpx.AsyncClient() as http:
        resp = await http.post(
            erp_url,
            content=_status_request(ERP_TEST_USER, "pé", 1, "10245").encode(),
            headers={"Content-Type": "text/xml; charset=utf-8"},
        )
    assert resp.status_code == 200 and "<code>105</code>" in resp.text


async def test_query_by_factory_order_number(erp_url: str) -> None:
    """Regression for R2a-08: queryType=2 was unreachable because the XSD only allowed digits."""
    async with httpx.AsyncClient() as http:
        resp = await http.post(
            erp_url,
            content=_status_request(ERP_TEST_USER, ERP_TEST_PASSWORD, 2, "F0010247").encode(),
            headers={"Content-Type": "text/xml"},
        )
    assert resp.status_code == 200 and "<factoryOrderNumber>F0010247</factoryOrderNumber>" in resp.text


async def test_oversized_request_refused_before_buffering(erp_url: str) -> None:
    """Regression for R2a-07: refused on Content-Length (and on streamed size) with a Client fault."""
    async with httpx.AsyncClient() as http:
        resp = await http.post(erp_url, content=b"x" * (300 * 1024), headers={"Content-Type": "text/xml"})
    assert resp.status_code == 500 and "too large" in resp.text
