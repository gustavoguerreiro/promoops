"""Adapter for the legacy ERP SOAP order service (ADR-0007, spec 2a).

Translates the ERP contract into domain records and ERP failures into stable error codes. It never
forwards caller tokens (it uses its own service credential) and never logs SOAP bodies or exception
text: zeep embeds raw response content in exception messages.
"""

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from lxml import etree
from pydantic import SecretStr
from zeep import AsyncClient, Settings
from zeep import exceptions as zeep_exc
from zeep.proxy import AsyncServiceProxy
from zeep.transports import AsyncTransport

from promoops.errors import DomainError
from promoops.orders.domain import (
    FactoryOrderStatus,
    OpenOrderRecord,
    OrderNotFoundError,
    OrderStatusRecord,
    PurchaseOrderLineRecord,
    PurchaseOrderRecord,
    from_erp_po_number,
    to_erp_po_number,
)

logger = logging.getLogger(__name__)

NAMESPACE = "urn:promoops:legacy-erp:orders:v1"
BINDING = f"{{{NAMESPACE}}}OrderServiceBinding"
WS_VERSION = "1.0.0"
ERP_NOT_FOUND, ERP_AUTH_FAILED = 100, 105
RETRYABLE_HTTP_STATUS = frozenset({502, 503, 504})
# Connection-level failures worth retrying. Other httpx transport errors (unsupported protocol, local protocol
# or proxy errors) are configuration bugs: retrying them only hides the problem (review R2a-05).
RETRYABLE_TRANSPORT_ERRORS = (
    httpx.ConnectError,
    httpx.ReadError,
    httpx.WriteError,
    httpx.RemoteProtocolError,
)
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_UNIT_PRICE = Decimal("1000000")


class ErpError(DomainError):
    code = "ERP_ERROR"
    audit_outcome = "upstream_error"


class ErpUnavailableError(ErpError):
    code = "ERP_UNAVAILABLE"


class ErpTimeoutError(ErpError):
    code = "ERP_TIMEOUT"


class ErpBadResponseError(ErpError):
    code = "ERP_BAD_RESPONSE"


@dataclass(frozen=True)
class RetryPolicy:
    """Bounded exponential backoff with full jitter. Applies only to idempotent reads."""

    max_retries: int = 2
    base_delay_seconds: float = 0.2
    max_delay_seconds: float = 2.0

    def delay(self, attempt: int, rng: random.Random) -> float:
        return rng.uniform(0, min(self.max_delay_seconds, self.base_delay_seconds * (2**attempt)))


class _ResponseTooLargeError(Exception):
    pass


class BoundedAsyncTransport(AsyncTransport):  # zeep is untyped (ignore_missing_imports)
    """zeep transport that streams responses with a hard size cap and never logs SOAP envelopes.

    zeep's stock AsyncTransport buffers unbounded bodies (parsed synchronously on the event loop) and logs
    the full request envelope, credentials included, at DEBUG (review R2a-01, R2a-02).
    """

    def __init__(
        self, *, client: httpx.AsyncClient, wsdl_client: httpx.Client, max_response_bytes: int
    ) -> None:
        super().__init__(client=client, wsdl_client=wsdl_client)
        self._max_response_bytes = max_response_bytes

    async def post(self, address: str, message: bytes, headers: dict[str, str]) -> httpx.Response:
        async with self.client.stream("POST", address, content=message, headers=headers) as response:
            declared = response.headers.get("content-length")
            if declared is not None and declared.isdigit() and int(declared) > self._max_response_bytes:
                raise _ResponseTooLargeError
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > self._max_response_bytes:
                    raise _ResponseTooLargeError
        # The body is already decoded: drop encoding/length headers so it is not decoded twice.
        clean = {
            k: v
            for k, v in response.headers.items()
            if k.lower() not in ("content-encoding", "content-length")
        }
        return httpx.Response(
            response.status_code, headers=clean, content=bytes(body), request=response.request
        )


class _Retryable(Exception):
    def __init__(self, error: ErpError) -> None:
        super().__init__(error.message)
        self.error = error


class LegacyErpClient:
    def __init__(
        self,
        *,
        wsdl_path: Path,
        endpoint_url: str,
        username: str,
        password: SecretStr,
        timeout_seconds: float = 3.0,
        retry: RetryPolicy | None = None,
        http_client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: random.Random | None = None,
        erp_time_zone: str = "America/New_York",
        max_response_bytes: int = MAX_RESPONSE_BYTES,
    ) -> None:
        self._username = username
        self._password = password
        self._timeout = timeout_seconds
        self._retry = retry or RetryPolicy()
        self._sleep = sleep
        self._rng = rng or random.Random()  # noqa: S311 - jitter, not cryptography
        self._erp_tz = ZoneInfo(erp_time_zone)
        self._http = http_client or httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds))
        self._owns_http = http_client is None
        # zeep's defaults leave DTDs and external references allowed; untrusted responses need them off.
        settings = Settings(
            strict=True, forbid_dtd=True, forbid_entities=True, forbid_external=True, xml_huge_tree=False
        )
        # The WSDL is a local, reviewed contract file: never fetched from the network at runtime (ADR-0007).
        # zeep insists on a sync client for WSDL loading; it is only needed during construction.
        with httpx.Client() as wsdl_client:
            transport = BoundedAsyncTransport(
                client=self._http, wsdl_client=wsdl_client, max_response_bytes=max_response_bytes
            )
            self._zeep = AsyncClient(str(wsdl_path), transport=transport, settings=settings)
        # zeep's AsyncClient.create_service() is inherited from the sync client and returns a *sync* proxy
        # whose calls are never awaited; build the async proxy explicitly with our configured address.
        self._service = AsyncServiceProxy(self._zeep, self._zeep.wsdl.bindings[BINDING], address=endpoint_url)

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    # ------------------------------------------------------------------ transport and error policy

    async def _call(self, operation: str, **params: Any) -> Any:
        last: ErpError | None = None
        for attempt in range(self._retry.max_retries + 1):
            started = time.perf_counter()
            try:
                result = await self._attempt(operation, params)
                logger.info(
                    "erp_call",
                    extra={
                        "operation": operation,
                        "attempt": attempt + 1,
                        "outcome": "ok",
                        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                    },
                )
                return result
            except _Retryable as retryable:
                last = retryable.error
                logger.warning(
                    "erp_call",
                    extra={
                        "operation": operation,
                        "attempt": attempt + 1,
                        "outcome": last.code,
                        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                    },
                )
                if attempt < self._retry.max_retries:
                    await self._sleep(self._retry.delay(attempt, self._rng))
        assert last is not None
        raise last

    async def _attempt(self, operation: str, params: dict[str, Any]) -> Any:
        method = getattr(self._service, operation)
        try:
            async with asyncio.timeout(self._timeout):
                return await method(
                    wsVersion=WS_VERSION,
                    id=self._username,
                    password=self._password.get_secret_value(),
                    **params,
                )
        except TimeoutError:
            raise _Retryable(ErpTimeoutError("The ERP did not answer in time.")) from None
        except httpx.TimeoutException:
            raise _Retryable(ErpTimeoutError("The ERP did not answer in time.")) from None
        except RETRYABLE_TRANSPORT_ERRORS:
            raise _Retryable(ErpUnavailableError("The ERP is unreachable.")) from None
        except _ResponseTooLargeError:
            raise ErpBadResponseError("The ERP response exceeded the size limit.") from None
        except httpx.DecodingError:
            raise ErpBadResponseError("The ERP returned an undecodable response.") from None
        except httpx.TransportError:
            logger.error("erp_transport_misconfigured")
            raise ErpError("The ERP integration is misconfigured.") from None
        except zeep_exc.TransportError as exc:
            if exc.status_code in RETRYABLE_HTTP_STATUS:
                raise _Retryable(ErpUnavailableError("The ERP is temporarily unavailable.")) from None
            if exc.status_code == 200:
                raise ErpBadResponseError("The ERP returned an unreadable response.") from None
            raise ErpError(f"The ERP returned HTTP {exc.status_code}.") from None
        except zeep_exc.Fault:
            # SOAP faults are deterministic for the request: retrying would not help.
            raise ErpError("The ERP reported an internal error.") from None
        except (
            zeep_exc.DTDForbidden,
            zeep_exc.EntitiesForbidden,
            zeep_exc.ExternalReferenceForbidden,
            zeep_exc.XMLSyntaxError,
            zeep_exc.XMLParseError,
            zeep_exc.ValidationError,
            etree.XMLSyntaxError,
        ):
            raise ErpBadResponseError("The ERP returned an invalid or unsafe response.") from None
        except zeep_exc.Error:
            # Any other zeep failure is about the response content, never the caller's input.
            raise ErpBadResponseError("The ERP response could not be interpreted.") from None

    def _check_inband_error(self, response: Any, *, subject: str) -> None:
        error = getattr(response, "ErrorMessage", None)
        if error is None:
            return
        if error.code == ERP_NOT_FOUND:
            raise OrderNotFoundError(f"{subject} was not found in the ERP.")
        if error.code == ERP_AUTH_FAILED:
            # A configuration problem on our side; callers get no detail about credentials.
            logger.error("erp_authentication_failed")
            raise ErpError("The ERP rejected the integration request.")
        raise ErpError(f"The ERP returned error code {int(error.code)}.")

    def _utc(self, local: datetime) -> datetime:
        # The ERP emits local wall-clock time without a zone (legacy behaviour).
        aware = local if local.tzinfo is not None else local.replace(tzinfo=self._erp_tz)
        return aware.astimezone(UTC)

    # ------------------------------------------------------------------------------ operations

    async def get_order_status(self, purchase_order_number: str) -> OrderStatusRecord:
        erp_number = to_erp_po_number(purchase_order_number)
        response = await self._call("GetOrderStatus", queryType=1, referenceNumber=erp_number)
        self._check_inband_error(response, subject=purchase_order_number)
        try:
            status = response.OrderStatusArray.OrderStatus[0]
            details = tuple(
                FactoryOrderStatus(
                    factory_order_number=str(d.factoryOrderNumber),
                    status_code=int(d.statusID),
                    erp_status_text=d.statusName,
                    expected_ship_date=_as_date(d.expectedShipDate),
                    expected_delivery_date=_as_date(d.expectedDeliveryDate),
                    erp_explanation=d.additionalExplanation,
                    status_as_of=self._utc(d.validTimestamp),
                )
                for d in status.OrderStatusDetailArray.OrderStatusDetail
            )
            return OrderStatusRecord(from_erp_po_number(status.purchaseOrderNumber), details)
        except (AttributeError, IndexError, TypeError, ValueError):
            raise ErpBadResponseError("The ERP response is missing required order status data.") from None

    async def get_purchase_order(self, purchase_order_number: str) -> PurchaseOrderRecord:
        erp_number = to_erp_po_number(purchase_order_number)
        response = await self._call("GetPurchaseOrder", purchaseOrderNumber=erp_number)
        self._check_inband_error(response, subject=purchase_order_number)
        try:
            po = response.PurchaseOrder
            lines = tuple(
                PurchaseOrderLineRecord(
                    line_number=int(item.lineNumber),
                    erp_item_number=str(item.itemNumber),
                    description=str(item.description),
                    quantity_ordered=_non_negative(int(item.quantityOrdered)),
                    quantity_shipped=_non_negative(int(item.quantityShipped)),
                    unit_price=_price(item.unitPrice),
                    decoration_code=item.decorationCode,
                )
                for item in po.LineItemArray.LineItem
            )
            return PurchaseOrderRecord(
                purchase_order_number=from_erp_po_number(po.purchaseOrderNumber),
                customer_number=str(po.customerNumber),
                customer_name=str(po.customerName),
                order_date=_require_date(po.orderDate),
                requested_in_hands_date=_as_date(po.requestedInHandsDate),
                currency=str(po.currency),
                lines=lines,
            )
        except (AttributeError, TypeError, ValueError, ArithmeticError):
            raise ErpBadResponseError("The ERP response is missing required purchase order data.") from None

    async def get_open_orders_page(
        self, page_number: int, page_size: int
    ) -> tuple[list[OpenOrderRecord], int]:
        response = await self._call("GetOpenOrders", pageNumber=page_number, pageSize=page_size)
        self._check_inband_error(response, subject="Open orders")
        try:
            raw = response.OpenOrderArray.OpenOrder if response.OpenOrderArray is not None else []
            if len(raw) > page_size:
                raise ValueError("ERP returned more rows than requested")
            orders = [
                OpenOrderRecord(
                    purchase_order_number=from_erp_po_number(o.purchaseOrderNumber),
                    factory_order_number=str(o.factoryOrderNumber),
                    status_code=int(o.statusID),
                    expected_ship_date=_as_date(o.expectedShipDate),
                    expected_delivery_date=_as_date(o.expectedDeliveryDate),
                    requested_in_hands_date=_as_date(o.requestedInHandsDate),
                )
                for o in raw
            ]
            return orders, int(response.totalPages or 1)
        except (AttributeError, TypeError, ValueError):
            raise ErpBadResponseError("The ERP response is missing required open order data.") from None


def _non_negative(value: int) -> int:
    if value < 0:
        raise ValueError("negative quantity")
    return value


def _price(value: Any) -> Decimal:
    """Money from an untrusted system: finite, non-negative, bounded, or the response is rejected."""
    price = Decimal(value)
    if not price.is_finite() or price < 0 or price > MAX_UNIT_PRICE:
        raise ValueError("implausible unit price")
    return price


def _as_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raise TypeError("expected a date")


def _require_date(value: Any) -> date:
    result = _as_date(value)
    if result is None:
        raise ValueError("missing date")
    return result
