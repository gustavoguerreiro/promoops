"""Adapter for the carrier REST API (spec 2b). HTTPX + Pydantic-validated responses + explicit error policy.

- The endpoint comes from configuration only: no URL or path ever comes from a caller (no SSRF surface).
- The API key is a service credential. It is never logged and never mixed with the caller's token.
- Every response is size-capped and schema-validated: carrier data is untrusted input.
"""

import asyncio
import logging
import random
import re
import time
from collections.abc import Awaitable, Callable
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal, TypeVar

import httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr, ValidationError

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
from promoops.log import correlation_id_var

logger = logging.getLogger(__name__)

MAX_RESPONSE_BYTES = 256 * 1024
_TRACKING_RE = re.compile(r"PZ[0-9]{10}")
ServiceLevel = Literal["GROUND", "TWO_DAY", "OVERNIGHT"]
ShipmentStatus = Literal["LABEL_CREATED", "IN_TRANSIT", "OUT_FOR_DELIVERY", "DELIVERED", "EXCEPTION"]
M = TypeVar("M", bound=BaseModel)


# --------------------------------------------------------------------------------------------- errors


class CarrierError(DomainError):
    code = "CARRIER_ERROR"
    audit_outcome = "upstream_error"


class CarrierUnavailableError(CarrierError):
    code = "CARRIER_UNAVAILABLE"


class CarrierTimeoutError(CarrierError):
    code = "CARRIER_TIMEOUT"


class CarrierBadResponseError(CarrierError):
    code = "CARRIER_BAD_RESPONSE"


class CarrierRateLimitedError(CarrierError):
    code = "CARRIER_RATE_LIMITED"


class ShipmentNotFoundError(DomainError):
    code = "SHIPMENT_NOT_FOUND"


class UnserviceableDestinationError(DomainError):
    code = "UNSERVICEABLE_DESTINATION"


# ------------------------------------------------------------------------- response contracts (untrusted)


class _Model(BaseModel):
    # Unknown fields are ignored (the carrier may add fields); known fields are strictly bounded.
    model_config = ConfigDict(extra="ignore", frozen=True)


Money = Annotated[Decimal, Field(ge=0, le=1_000_000, allow_inf_nan=False, max_digits=12, decimal_places=2)]


class CarrierQuote(_Model):
    service_level: ServiceLevel
    amount: Money
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    transit_business_days: Annotated[int, Field(ge=0, le=30)]
    expires_at: AwareDatetime


class CarrierQuotes(_Model):
    quotes: Annotated[list[CarrierQuote], Field(max_length=10)]


class CarrierTransitTime(_Model):
    service_level: ServiceLevel
    transit_business_days: Annotated[int, Field(ge=0, le=30)]


class CarrierTransitTimes(_Model):
    transit_times: Annotated[list[CarrierTransitTime], Field(max_length=10)]


class CarrierEvent(_Model):
    occurred_at: AwareDatetime
    code: Annotated[str, Field(max_length=8)]
    location: Annotated[str, Field(max_length=80)]
    description: Annotated[str, Field(max_length=500)]


class CarrierShipment(_Model):
    tracking_number: Annotated[str, Field(pattern=r"^PZ[0-9]{10}$")]
    status: ShipmentStatus
    service_level: ServiceLevel
    origin_postal_code: Annotated[str, Field(pattern=r"^[0-9]{5}$")]
    destination_postal_code: Annotated[str, Field(pattern=r"^[0-9]{5}$")]
    promised_delivery_date: date
    exception_reason: Annotated[str | None, Field(pattern=r"^[A-Z_]{1,40}$")] = None
    events: Annotated[list[CarrierEvent], Field(max_length=200)]


class CarrierShipmentList(_Model):
    shipments: Annotated[list[CarrierShipment], Field(max_length=100)]


class _Retry(Exception):
    def __init__(self, error: CarrierError, wait_seconds: float | None = None) -> None:
        super().__init__(error.message)
        self.error = error
        self.wait_seconds = wait_seconds  # explicit wait (Retry-After); None = jittered backoff


class _NotFound(Exception):
    pass


class _Unprocessable(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


_RETRY_AFTER_RE = re.compile(r"[0-9]{1,6}")


def parse_retry_after(value: str | None) -> float | None:
    """Delta-seconds only (ASCII digits, bounded). HTTP-dates and anything odd mean 'unknown', and callers
    then fail fast. A strict pattern: `isdigit()` accepts '²' and unbounded digit runs that crash
    int()/float() (review R2b-02)."""
    if value is None or not _RETRY_AFTER_RE.fullmatch(value.strip()):
        return None
    return float(value.strip())


class CarrierClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: SecretStr,
        timeout_seconds: float = 2.0,
        retry: RetryPolicy | None = None,
        max_retry_after_seconds: float = 2.0,
        http_client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: random.Random | None = None,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._api_key = api_key
        self._timeout = timeout_seconds
        self._retry = retry or RetryPolicy()
        self._max_retry_after = max_retry_after_seconds
        # trust_env=False: proxy env vars / .netrc must not silently apply to a client carrying the API key.
        self._http = http_client or httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds), trust_env=False)
        self._owns_http = http_client is None
        self._sleep = sleep
        self._rng = rng or random.Random()  # noqa: S311 - jitter, not cryptography
        self._max_bytes = max_response_bytes

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    # ------------------------------------------------------------------ transport and error policy

    async def _request(
        self,
        method: str,
        path: str,
        model: type[M],
        *,
        json: Any = None,
        params: dict[str, Any] | None = None,
    ) -> M:
        last: CarrierError | None = None
        for attempt in range(self._retry.max_retries + 1):
            started = time.perf_counter()
            try:
                result = await self._attempt(method, path, model, json=json, params=params)
                self._log(path, attempt, "ok", started)
                return result
            except _Retry as retry:
                last = retry.error
                self._log(path, attempt, last.code, started)
                if attempt >= self._retry.max_retries:
                    break
                await self._sleep(
                    retry.wait_seconds
                    if retry.wait_seconds is not None
                    else self._retry.delay(attempt, self._rng)
                )
        assert last is not None
        raise last

    def _log(self, path: str, attempt: int, outcome: str, started: float) -> None:
        telemetry.record_integration("carrier_api", outcome, time.perf_counter() - started)
        logger.info(
            "carrier_call",
            extra={
                "path": path.split("?", 1)[0],
                "attempt": attempt + 1,
                "outcome": outcome,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )

    async def _attempt(
        self, method: str, path: str, model: type[M], *, json: Any, params: dict[str, Any] | None
    ) -> M:
        headers = {
            "X-Api-Key": self._api_key.get_secret_value(),
            "Accept": "application/json",
            **IDENTITY_ENCODING,
        }
        if (cid := correlation_id_var.get()) is not None:
            headers["X-Correlation-ID"] = cid  # lets the carrier's logs be joined with ours
        try:
            async with asyncio.timeout(self._timeout):
                async with self._http.stream(
                    method, f"{self._base}{path}", json=json, params=params, headers=headers
                ) as response:
                    status = response.status_code
                    retry_after = response.headers.get("retry-after")
                    body = await read_capped(response, self._max_bytes)
        except (TimeoutError, httpx.TimeoutException):
            raise _Retry(CarrierTimeoutError("The carrier did not answer in time.")) from None
        except RETRYABLE_TRANSPORT_ERRORS:
            raise _Retry(CarrierUnavailableError("The carrier is unreachable.")) from None
        except ResponseTooLargeError:
            raise CarrierBadResponseError("The carrier response exceeded the size limit.") from None
        except (httpx.DecodingError, UnexpectedContentEncodingError):
            raise CarrierBadResponseError("The carrier returned an undecodable response.") from None
        except httpx.TransportError:
            logger.error("carrier_transport_misconfigured")
            raise CarrierError("The carrier integration is misconfigured.") from None

        if status == 200:
            try:
                return model.model_validate_json(body)
            except ValidationError:
                raise CarrierBadResponseError("The carrier returned an invalid response.") from None
        if status == 429:
            wait = parse_retry_after(retry_after)
            if wait is not None and wait <= self._max_retry_after:
                raise _Retry(CarrierRateLimitedError("The carrier is rate limiting requests."), wait)
            # Waiting longer would stall the agent; report instead of blocking (spec 2b §4).
            raise CarrierRateLimitedError("The carrier is rate limiting requests; retry later.")
        if status in RETRYABLE_HTTP_STATUS:
            raise _Retry(CarrierUnavailableError("The carrier is temporarily unavailable."))
        if status == 404:
            raise _NotFound
        if status == 422:
            raise _Unprocessable(_error_code(body))
        if status in (401, 403):
            logger.error("carrier_authentication_failed")  # our configuration problem; no detail to callers
            raise CarrierError("The carrier rejected the integration request.")
        raise CarrierError(f"The carrier returned HTTP {status}.")

    # ------------------------------------------------------------------------------ operations

    async def get_rates(
        self, *, origin: str, destination: str, total_weight_lb: Decimal, package_count: int, ship_date: date
    ) -> list[CarrierQuote]:
        payload = {
            "origin_postal_code": origin,
            "destination_postal_code": destination,
            "total_weight_lb": format(total_weight_lb, "f"),  # never "1E+3" (review I-2)
            "package_count": package_count,
            "ship_date": ship_date.isoformat(),
        }
        try:
            quotes = list((await self._request("POST", "/v1/rates", CarrierQuotes, json=payload)).quotes)
        except _Unprocessable as exc:
            raise _unprocessable_error(exc.code) from None
        except _NotFound:
            raise CarrierError("The carrier rates endpoint was not found.") from None
        levels = [q.service_level for q in quotes]
        if len(set(levels)) != len(levels) or len({q.currency for q in quotes}) > 1:
            # Sorting "cheapest first" across currencies or duplicate levels would be meaningless (R2b-06).
            raise CarrierBadResponseError("The carrier returned inconsistent quotes.")
        return quotes

    async def get_transit_times(self, *, origin: str, destination: str) -> list[CarrierTransitTime]:
        params = {"origin_postal_code": origin, "destination_postal_code": destination}
        try:
            result = await self._request("GET", "/v1/transit-times", CarrierTransitTimes, params=params)
        except _Unprocessable as exc:
            raise _unprocessable_error(exc.code) from None
        except _NotFound:
            raise CarrierError("The carrier transit endpoint was not found.") from None
        return list(result.transit_times)

    async def get_shipment(self, tracking_number: str) -> CarrierShipment:
        # Defence in depth: the value becomes part of a URL path, so it is re-validated here even though the
        # tool schema already enforces the pattern (review R2b-05).
        if not _TRACKING_RE.fullmatch(tracking_number):
            raise ValueError("invalid tracking number")
        try:
            shipment = await self._request("GET", f"/v1/shipments/{tracking_number}", CarrierShipment)
        except _NotFound:
            raise ShipmentNotFoundError(f"Shipment {tracking_number} was not found at the carrier.") from None
        except _Unprocessable:
            raise CarrierError("The carrier rejected the tracking request.") from None
        if shipment.tracking_number != tracking_number:
            raise CarrierBadResponseError("The carrier returned a different shipment than requested.")
        return shipment

    async def list_shipments(self, *, status: ShipmentStatus, limit: int) -> list[CarrierShipment]:
        try:
            result = await self._request(
                "GET", "/v1/shipments", CarrierShipmentList, params={"status": status, "limit": limit}
            )
        except (_NotFound, _Unprocessable):
            raise CarrierError("The carrier rejected the shipment list request.") from None
        if any(s.status != status for s in result.shipments) or len(result.shipments) > limit:
            raise CarrierBadResponseError("The carrier returned shipments that do not match the request.")
        return list(result.shipments)


def _error_code(body: bytes) -> str:
    try:
        parsed = _ErrorEnvelope.model_validate_json(body)
    except ValidationError:
        return "UNKNOWN"
    return parsed.error.code


def _unprocessable_error(code: str) -> DomainError:
    if code == "UNSERVICEABLE":
        return UnserviceableDestinationError("The carrier does not serve this destination.")
    return CarrierError("The carrier rejected the request.")


class _ErrorBody(_Model):
    code: Annotated[str, Field(max_length=40)]


class _ErrorEnvelope(_Model):
    error: _ErrorBody
