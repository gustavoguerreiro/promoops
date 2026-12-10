"""Adapter policies with a scripted HTTP transport: retry classification, size cap, money guards, log hygiene.

Regression tests for review findings R2a-01, -02, -04, -05 (docs/reviews/phase-2a-review.md).
"""

import io
import logging
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from promoops.integrations.legacy_erp import (
    ErpBadResponseError,
    ErpError,
    ErpUnavailableError,
    LegacyErpClient,
)
from promoops.integrations.resilience import RetryPolicy
from promoops.log import configure_logging
from tests.conftest import ERP_WSDL

SECRET = "SuperSecretPw1"
NS = "urn:promoops:legacy-erp:orders:v1"


def soap(payload: str) -> bytes:
    return (
        '<?xml version="1.0"?><soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
        f"<soap:Body>{payload}</soap:Body></soap:Envelope>"
    ).encode()


def po_response(unit_price: str = "4.85", qty: str = "10") -> bytes:
    return soap(
        f'<GetPurchaseOrderResponse xmlns="{NS}"><PurchaseOrder>'
        "<purchaseOrderNumber>10245</purchaseOrderNumber>"
        "<customerNumber>C1</customerNumber><customerName>X</customerName><orderDate>2026-12-01</orderDate>"
        "<currency>USD</currency><LineItemArray><LineItem><lineNumber>1</lineNumber><itemNumber>A</itemNumber>"
        f"<description>d</description><quantityOrdered>{qty}</quantityOrdered><quantityShipped>0</quantityShipped>"
        f"<unitPrice>{unit_price}</unitPrice></LineItem></LineItemArray></PurchaseOrder></GetPurchaseOrderResponse>"
    )


class Scripted:
    def __init__(self, respond: Callable[[httpx.Request], httpx.Response]) -> None:
        self.respond = respond
        self.requests = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        return self.respond(request)


def client_for(
    handler: Scripted, *, endpoint: str = "http://erp.test/erp/OrderService", **kw: Any
) -> LegacyErpClient:
    async def no_sleep(_: float) -> None:
        return None

    return LegacyErpClient(
        wsdl_path=ERP_WSDL,
        endpoint_url=endpoint,
        username="u",
        password=SecretStr(SECRET),
        retry=RetryPolicy(max_retries=2),
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        sleep=no_sleep,
        **kw,
    )


@pytest.mark.parametrize(
    ("status", "retried"), [(502, True), (503, True), (504, True), (500, False), (400, False)]
)
async def test_http_status_retry_classification(status: int, retried: bool) -> None:
    handler = Scripted(lambda _: httpx.Response(status, text="upstream says no"))
    with pytest.raises(ErpError) as exc_info:
        await client_for(handler).get_order_status("PO-10245")
    assert handler.requests == (3 if retried else 1)
    assert isinstance(exc_info.value, ErpUnavailableError) is retried


async def test_misconfigured_endpoint_is_not_retried() -> None:
    """R2a-05: an unsupported protocol is a configuration bug, not a transient outage."""
    real = httpx.AsyncClient()  # no MockTransport: let httpx itself reject the scheme
    client = LegacyErpClient(
        wsdl_path=ERP_WSDL,
        endpoint_url="ftp://erp.test/x",
        username="u",
        password=SecretStr(SECRET),
        retry=RetryPolicy(max_retries=2),
        http_client=real,
    )
    with pytest.raises(ErpError) as exc_info:
        await client.get_order_status("PO-10245")
    assert type(exc_info.value) is ErpError
    await real.aclose()


async def test_undecodable_body_is_bad_response() -> None:
    handler = Scripted(
        lambda _: httpx.Response(200, headers={"Content-Encoding": "gzip"}, content=b"not gzip")
    )
    with pytest.raises(ErpBadResponseError):
        await client_for(handler).get_order_status("PO-10245")
    assert handler.requests == 1


@pytest.mark.parametrize("declare_length", [True, False])
async def test_oversized_response_rejected_before_parsing(declare_length: bool) -> None:
    """R2a-02: a huge ERP response must not be buffered and parsed on the event loop."""
    big = soap(
        f'<GetOpenOrdersResponse xmlns="{NS}"><totalPages>1</totalPages></GetOpenOrdersResponse>'
    ) + b" " * (2 * 1024 * 1024)

    def respond(_: httpx.Request) -> httpx.Response:
        if declare_length:
            return httpx.Response(200, content=big, headers={"Content-Type": "text/xml"})
        return httpx.Response(200, stream=httpx.ByteStream(big), headers={"Content-Type": "text/xml"})

    handler = Scripted(respond)
    with pytest.raises(ErpBadResponseError, match="size limit"):
        await client_for(handler).get_open_orders_page(1, 10)


@pytest.mark.parametrize(("price", "qty"), [("NaN", "1"), ("-5.00", "1"), ("1E+100000", "1"), ("4.85", "-3")])
async def test_implausible_money_from_erp_is_bad_response(price: str, qty: str) -> None:
    """R2a-04: upstream data problems must never surface as the caller's INVALID_ARGUMENT."""
    handler = Scripted(
        lambda _: httpx.Response(200, content=po_response(price, qty), headers={"Content-Type": "text/xml"})
    )
    with pytest.raises(ErpBadResponseError):
        await client_for(handler).get_purchase_order("PO-10245")


async def test_valid_po_response_parses() -> None:
    handler = Scripted(
        lambda _: httpx.Response(200, content=po_response(), headers={"Content-Type": "text/xml"})
    )
    po = await client_for(handler).get_purchase_order("PO-10245")
    assert str(po.lines[0].unit_price) == "4.85"


async def test_page_with_more_rows_than_requested_is_rejected() -> None:
    rows = "".join(
        f"<OpenOrder><purchaseOrderNumber>{10000 + i}</purchaseOrderNumber>"
        f"<factoryOrderNumber>F{i}</factoryOrderNumber>"
        "<statusID>30</statusID></OpenOrder>"
        for i in range(5)
    )
    body = soap(f'<GetOpenOrdersResponse xmlns="{NS}"><OpenOrderArray>{rows}</OpenOrderArray>'
                "<totalPages>1</totalPages></GetOpenOrdersResponse>")  # fmt: skip
    handler = Scripted(lambda _: httpx.Response(200, content=body, headers={"Content-Type": "text/xml"}))
    with pytest.raises(ErpBadResponseError):
        await client_for(handler).get_open_orders_page(1, 2)


async def test_erp_password_never_reaches_logs_even_at_debug() -> None:
    """R2a-01: zeep logs whole envelopes at DEBUG; our logging config must keep the credential out."""
    configure_logging("DEBUG")
    stream = io.StringIO()
    logging.getLogger().handlers[0].stream = stream  # type: ignore[attr-defined]
    try:
        handler = Scripted(lambda _: httpx.Response(503, text="no"))
        with pytest.raises(ErpUnavailableError):
            await client_for(handler).get_order_status("PO-10245")
        assert SECRET not in stream.getvalue()
        assert "erp_call" in stream.getvalue()  # logging itself still works
    finally:
        configure_logging("INFO")
