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
from typing import Any, Literal
from zoneinfo import ZoneInfo

import httpx
from lxml import etree
from pydantic import SecretStr
from zeep import AsyncClient, Settings
from zeep import exceptions as zeep_exc
from zeep.proxy import AsyncServiceProxy
from zeep.transports import AsyncTransport

from promoops import telemetry
from promoops.errors import DomainError
from promoops.integrations.resilience import (
    IDENTITY_ENCODING,
    RETRYABLE_HTTP_STATUS,
    RETRYABLE_TRANSPORT_ERRORS,
    ResponseTooLargeError,
    RetryPolicy,
    UnexpectedContentEncodingError,
    read_capped,
)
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


SubmitOutcome = Literal["ACCEPTED", "DUPLICATE", "REJECTED", "CONFLICT", "NOT_SENT", "UNCERTAIN"]
# In-band codes that are definitive business rejections: the ERP created nothing (review R4c-02).
ERP_BUSINESS_REJECTIONS = frozenset({100, 210, 220})
ERP_REFERENCE_CONFLICT = 230


@dataclass(frozen=True)
class ErpSubmitLine:
    item_number: str
    description: str
    quantity: int
    extended_amount: Decimal


@dataclass(frozen=True)
class ErpSubmitOrder:
    client_reference: str
    customer_number: str
    currency: str
    requested_in_hands_date: date
    lines: tuple[ErpSubmitLine, ...]
    order_total: Decimal


@dataclass(frozen=True)
class ErpSubmitResult:
    """What we can *know* after one send (spec 4c, FR-4c-4). UNCERTAIN means: the ERP may have committed."""

    outcome: SubmitOutcome
    purchase_order_number: str | None = None  # "PO-<n>"
    factory_order_number: str | None = None
    order_total: Decimal | None = None
    error_code: str | None = None


@dataclass(frozen=True)
class ErpOrderReference:
    purchase_order_number: str
    factory_order_number: str
    order_total: Decimal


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
        headers = {**headers, **IDENTITY_ENCODING}
        async with self.client.stream("POST", address, content=message, headers=headers) as response:
            body = await read_capped(response, self._max_response_bytes)
        # The body is already decoded: drop encoding/length headers so it is not decoded twice.
        clean = {
            k: v
            for k, v in response.headers.items()
            if k.lower() not in ("content-encoding", "content-length")
        }
        return httpx.Response(response.status_code, headers=clean, content=body, request=response.request)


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
        # trust_env=False: proxy env vars / .netrc must not silently apply to a client carrying credentials.
        self._http = http_client or httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds), trust_env=False)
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
                telemetry.record_integration("legacy_erp", "ok", time.perf_counter() - started)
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
                telemetry.record_integration("legacy_erp", last.code, time.perf_counter() - started)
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
        except ResponseTooLargeError:
            raise ErpBadResponseError("The ERP response exceeded the size limit.") from None
        except (httpx.DecodingError, UnexpectedContentEncodingError):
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

    async def submit_purchase_order(self, order: ErpSubmitOrder) -> ErpSubmitResult:
        """Exactly one send, no retry (spec 4c): only a refused connection proves nothing was sent; every
        other failure after the request may have left an order in the ERP and is reported as UNCERTAIN."""
        params = {
            "clientReference": order.client_reference,
            "customerNumber": order.customer_number,
            "currency": order.currency,
            "requestedInHandsDate": order.requested_in_hands_date,
            "LineItemArray": {
                "LineItem": [
                    {"lineNumber": n, "itemNumber": line.item_number, "description": line.description[:40],
                     "quantity": line.quantity, "extendedAmount": line.extended_amount}
                    for n, line in enumerate(order.lines, start=1)
                ]
            },
            "orderTotal": order.order_total,
        }  # fmt: skip
        method = self._service.SubmitPurchaseOrder
        started = time.perf_counter()
        try:
            async with asyncio.timeout(self._timeout):
                response = await method(
                    wsVersion=WS_VERSION,
                    id=self._username,
                    password=self._password.get_secret_value(),
                    **params,
                )
        except (httpx.ConnectError, httpx.ConnectTimeout):
            result = ErpSubmitResult("NOT_SENT", error_code="ERP_UNAVAILABLE")
        except (TimeoutError, httpx.TimeoutException):
            result = ErpSubmitResult("UNCERTAIN", error_code="ERP_TIMEOUT")
        except zeep_exc.Fault:
            result = ErpSubmitResult("UNCERTAIN", error_code="ERP_FAULT")
        except zeep_exc.TransportError as exc:
            code = "ERP_HTTP_5XX" if exc.status_code >= 500 else "ERP_HTTP_ERROR"
            result = ErpSubmitResult("UNCERTAIN", error_code=code)
        except Exception:  # noqa: BLE001 - any failure after sending is ambiguous by definition
            result = ErpSubmitResult("UNCERTAIN", error_code="ERP_BAD_RESPONSE")
        else:
            result = self._submit_result(response)
        logger.info(
            "erp_submit",
            extra={"outcome": result.outcome, "error_code": result.error_code,
                   "duration_ms": round((time.perf_counter() - started) * 1000, 1)},
        )  # fmt: skip
        return result

    def _submit_result(self, response: Any) -> ErpSubmitResult:
        error = getattr(response, "ErrorMessage", None)
        if error is not None:
            code = int(error.code)
            if code == ERP_AUTH_FAILED:
                # Our credential is wrong: nothing was created and a retry after fixing it is safe.
                logger.error("erp_authentication_failed")
                return ErpSubmitResult("NOT_SENT", error_code="ERP_AUTH_FAILED")
            if code == ERP_REFERENCE_CONFLICT:
                return ErpSubmitResult("CONFLICT", error_code="ERP_REFERENCE_CONFLICT")
            if code in ERP_BUSINESS_REJECTIONS:
                return ErpSubmitResult("REJECTED", error_code=f"ERP_REJECTED_{code}")
            return ErpSubmitResult("UNCERTAIN", error_code=f"ERP_UNKNOWN_ERROR_{code}")
        try:
            total = _price(response.orderTotal)
            return ErpSubmitResult(
                "DUPLICATE" if bool(response.duplicate) else "ACCEPTED",
                purchase_order_number=from_erp_po_number(response.purchaseOrderNumber),
                factory_order_number=str(response.factoryOrderNumber),
                order_total=total,
            )
        except (AttributeError, TypeError, ValueError, ArithmeticError):
            # The ERP answered something we cannot interpret: it may still have created the order.
            return ErpSubmitResult("UNCERTAIN", error_code="ERP_BAD_RESPONSE")

    async def find_order_by_client_reference(self, client_reference: str) -> ErpOrderReference | None:
        """Read-only lookup for reconciliation; normal retry policy applies."""
        response = await self._call("FindOrderByClientReference", clientReference=client_reference)
        self._check_inband_error(response, subject="Client reference")
        try:
            if not bool(response.found):
                return None
            return ErpOrderReference(
                purchase_order_number=from_erp_po_number(response.purchaseOrderNumber),
                factory_order_number=str(response.factoryOrderNumber),
                order_total=_price(response.orderTotal),
            )
        except (AttributeError, TypeError, ValueError, ArithmeticError):
            raise ErpBadResponseError("The ERP lookup response is invalid.") from None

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
