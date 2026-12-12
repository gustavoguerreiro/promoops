"""Adapter for the product catalog GraphQL service (spec 2c).

The GraphQL documents below are fixed, version-controlled constants; only typed variables vary. No caller,
and certainly no LLM, can supply GraphQL text. Any top-level `errors` (including partial data) is a failure.
"""

import asyncio
import json
import logging
import random
import re
import time
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Annotated, Any, Literal

import httpx
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, SecretStr, ValidationError
from pydantic.alias_generators import to_camel

from promoops import telemetry
from promoops.catalog.domain import (
    CatalogProduct,
    CatalogSkuNotFoundError,
    CatalogVariant,
    DecorationMethod,
    PriceTier,
    ProductNotFoundError,
    ShippingAttributes,
)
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

MAX_RESPONSE_BYTES = 512 * 1024
Category = Literal["DRINKWARE", "WRITING", "BAGS"]

_PRODUCT_FIELDS = """
fragment ProductFields on ProductT {
  code name category description minimumQuantity pricingVersion imprintAreas
  shipping { unitsPerCarton cartonWeightLb }
  variants { sku color size active }
  priceTiers { minQuantity unitPrice currency }
  decorations {
    code name locations maxColors setupChargePerColor runChargePerUnitPerColor productionBusinessDays
  }
}
"""
SEARCH_PRODUCTS = (
    "query SearchProducts($filter: ProductFilter!, $first: Int!) {\n"
    "  products(filter: $filter, first: $first) { ...ProductFields }\n}\n" + _PRODUCT_FIELDS
)
PRODUCT_BY_CODE = (
    "query ProductByCode($code: String!) {\n  product(code: $code) { ...ProductFields }\n}\n"
    + _PRODUCT_FIELDS
)
PRODUCT_BY_SKU = (
    "query ProductBySku($sku: String!) {\n  productBySku(sku: $sku) { ...ProductFields }\n}\n"
    + _PRODUCT_FIELDS
)


class CatalogError(DomainError):
    code = "CATALOG_ERROR"
    audit_outcome = "upstream_error"


class CatalogUnavailableError(CatalogError):
    code = "CATALOG_UNAVAILABLE"


class CatalogTimeoutError(CatalogError):
    code = "CATALOG_TIMEOUT"


class CatalogBadResponseError(CatalogError):
    code = "CATALOG_BAD_RESPONSE"


# ------------------------------------------------------------------------ response contracts (untrusted)


class _Model(BaseModel):
    # strict=True: untrusted data must already have the right JSON type (no "100" -> 100, no true -> 1)
    # (review R2c-04). Money arrives as decimal *strings* and goes through _money below.
    model_config = ConfigDict(
        extra="ignore", frozen=True, alias_generator=to_camel, populate_by_name=True, strict=True
    )


_MONEY_RE = re.compile(r"[0-9]{1,6}(\.[0-9]{1,4})?")


def _money(value: Any) -> Decimal:
    """Plain decimal strings only: no floats, exponents, signs, spaces, NaN or signed zero (R2c-04/R2c-06).
    The result is canonical: two decimals unless the price genuinely needs four (4.85, not 4.8500)."""
    if type(value) is not str or not _MONEY_RE.fullmatch(value):
        raise ValueError("money must be a plain decimal string")
    amount = Decimal(value)
    cents = amount.quantize(Decimal("0.01"))
    return cents if cents == amount else amount.quantize(Decimal("0.0001"))


Money = Annotated[Decimal, BeforeValidator(_money), Field(le=100_000)]
PositiveMoney = Annotated[Decimal, BeforeValidator(_money), Field(gt=0, le=100_000)]
# Catalog text that is not the free-form description: constrained to a plain charset so it cannot carry
# multi-line instructions (review R2c-09). The description stays free text, labelled untrusted downstream.
Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9 .,'/()&+-]{1,200}$")]
Token = Annotated[str, Field(pattern=r"^[A-Z_]{1,20}$")]


class _Variant(_Model):
    sku: Annotated[str, Field(pattern=r"^[A-Z0-9]{2,12}(-[A-Z0-9]{1,12}){0,4}$")]
    color: Annotated[str, Field(pattern=r"^[A-Za-z -]{1,40}$")]
    size: Annotated[str | None, Field(pattern=r"^[A-Za-z0-9 .-]{1,20}$")] = None
    active: bool


class _Tier(_Model):
    min_quantity: Annotated[int, Field(ge=1, le=1_000_000)]
    unit_price: PositiveMoney
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]


class _Decoration(_Model):
    code: Annotated[str, Field(pattern=r"^[A-Z]{2}$")]
    name: Name
    locations: Annotated[list[Token], Field(min_length=1, max_length=8)]
    max_colors: Annotated[int, Field(ge=1, le=16)]
    setup_charge_per_color: Money
    run_charge_per_unit_per_color: Money
    production_business_days: Annotated[int, Field(ge=0, le=60)]


_WEIGHT_RE = re.compile(r"[0-9]{1,3}\.[0-9]")


def _weight(value: Any) -> Decimal:
    """Carton weight: a plain decimal string with one decimal place, e.g. '22.0' (pounds)."""
    if type(value) is not str or not _WEIGHT_RE.fullmatch(value):
        raise ValueError("carton weight must be a decimal string with one decimal place")
    return Decimal(value)


class _Shipping(_Model):
    units_per_carton: Annotated[int, Field(ge=1, le=10_000)]
    carton_weight_lb: Annotated[Decimal, BeforeValidator(_weight), Field(gt=0, le=150)]


class _Product(_Model):
    code: Annotated[str, Field(pattern=r"^[A-Z]{2,5}-[0-9]{3}$")]
    name: Name
    category: Category
    description: Annotated[str, Field(max_length=2000)]
    minimum_quantity: Annotated[int, Field(ge=1, le=100_000)]
    pricing_version: Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,40}$")]
    imprint_areas: Annotated[
        list[Annotated[str, Field(pattern=r"^[A-Za-z0-9 .x-]{1,60}$")]], Field(max_length=10)
    ]
    variants: Annotated[list[_Variant], Field(min_length=1, max_length=50)]
    price_tiers: Annotated[list[_Tier], Field(min_length=1, max_length=20)]
    decorations: Annotated[list[_Decoration], Field(max_length=10)]
    shipping: _Shipping


class _GraphQLError(BaseModel):
    message: Annotated[str, Field(max_length=2000)] = ""


class _Envelope(BaseModel):
    data: dict[str, Any] | None = None
    errors: list[_GraphQLError] | None = None


def _to_domain(p: _Product) -> CatalogProduct:
    tiers = sorted(p.price_tiers, key=lambda t: t.min_quantity)
    currencies = {t.currency for t in tiers}
    if len(currencies) != 1 or len({t.min_quantity for t in tiers}) != len(tiers):
        raise CatalogBadResponseError("The catalog returned an inconsistent price list.")
    if tiers[0].min_quantity > p.minimum_quantity:
        raise CatalogBadResponseError("The catalog price list does not cover the minimum quantity.")
    skus = [v.sku for v in p.variants]
    codes = [d.code for d in p.decorations]
    if len(set(skus)) != len(skus) or len(set(codes)) != len(codes):
        # Duplicates would make pricing pick one entry while the LLM is shown both (review R2c-05).
        raise CatalogBadResponseError("The catalog returned duplicate variants or decoration methods.")
    return CatalogProduct(
        code=p.code,
        name=p.name,
        category=p.category,
        description=p.description,
        minimum_quantity=p.minimum_quantity,
        variants=tuple(CatalogVariant(v.sku, v.color, v.size, v.active) for v in p.variants),
        price_tiers=tuple(PriceTier(t.min_quantity, t.unit_price) for t in tiers),
        currency=currencies.pop(),
        decorations=tuple(
            DecorationMethod(
                code=d.code,
                name=d.name,
                locations=tuple(d.locations),
                max_colors=d.max_colors,
                setup_charge_per_color=d.setup_charge_per_color,
                run_charge_per_unit_per_color=d.run_charge_per_unit_per_color,
                production_business_days=d.production_business_days,
            )
            for d in p.decorations
        ),
        imprint_areas=tuple(p.imprint_areas),
        pricing_version=p.pricing_version,
        shipping=ShippingAttributes(p.shipping.units_per_carton, p.shipping.carton_weight_lb),
    )


class _Retry(Exception):
    def __init__(self, error: CatalogError) -> None:
        super().__init__(error.message)
        self.error = error


class CatalogClient:
    def __init__(
        self,
        *,
        endpoint_url: str,
        api_key: SecretStr,
        timeout_seconds: float = 2.0,
        retry: RetryPolicy | None = None,
        http_client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: random.Random | None = None,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
    ) -> None:
        self._url = endpoint_url
        self._api_key = api_key
        self._timeout = timeout_seconds
        self._retry = retry or RetryPolicy()
        self._http = http_client or httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds), trust_env=False)
        self._owns_http = http_client is None
        self._sleep = sleep
        self._rng = rng or random.Random()  # noqa: S311 - jitter, not cryptography
        self._max_bytes = max_response_bytes

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def _execute(self, operation: str, document: str, variables: dict[str, Any]) -> dict[str, Any]:
        last: CatalogError | None = None
        for attempt in range(self._retry.max_retries + 1):
            started = time.perf_counter()
            try:
                data = await self._attempt(document, variables)
                self._log(operation, attempt, "ok", started)
                return data
            except _Retry as retry:
                last = retry.error
                self._log(operation, attempt, last.code, started)
                if attempt < self._retry.max_retries:
                    await self._sleep(self._retry.delay(attempt, self._rng))
        assert last is not None
        raise last

    def _log(self, operation: str, attempt: int, outcome: str, started: float) -> None:
        telemetry.record_integration("catalog_graphql", outcome, time.perf_counter() - started)
        logger.info(
            "catalog_call",
            extra={
                "operation": operation,
                "attempt": attempt + 1,
                "outcome": outcome,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )

    async def _attempt(self, document: str, variables: dict[str, Any]) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {self._api_key.get_secret_value()}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            **IDENTITY_ENCODING,
        }
        if (cid := correlation_id_var.get()) is not None:
            headers["X-Correlation-ID"] = cid
        try:
            async with asyncio.timeout(self._timeout):
                async with self._http.stream(
                    "POST", self._url, json={"query": document, "variables": variables}, headers=headers
                ) as response:
                    status = response.status_code
                    body = await read_capped(response, self._max_bytes)
        except (TimeoutError, httpx.TimeoutException):
            raise _Retry(CatalogTimeoutError("The catalog did not answer in time.")) from None
        except RETRYABLE_TRANSPORT_ERRORS:
            raise _Retry(CatalogUnavailableError("The catalog is unreachable.")) from None
        except ResponseTooLargeError:
            raise CatalogBadResponseError("The catalog response exceeded the size limit.") from None
        except (httpx.DecodingError, UnexpectedContentEncodingError):
            raise CatalogBadResponseError("The catalog returned an undecodable response.") from None
        except httpx.TransportError:
            logger.error("catalog_transport_misconfigured")
            raise CatalogError("The catalog integration is misconfigured.") from None

        if status in RETRYABLE_HTTP_STATUS:
            raise _Retry(CatalogUnavailableError("The catalog is temporarily unavailable."))
        if status in (401, 403):
            logger.error("catalog_authentication_failed")
            raise CatalogError("The catalog rejected the integration request.")
        if status != 200:
            raise CatalogError(f"The catalog returned HTTP {status}.")
        try:
            envelope = _Envelope.model_validate_json(body)
        except ValidationError:
            raise CatalogBadResponseError("The catalog returned an invalid response.") from None
        if envelope.errors:
            # Partial data is not trusted: a missing shard could silently drop products or prices (FR-2c-3).
            logger.warning("catalog_graphql_errors", extra={"count": len(envelope.errors)})
            raise CatalogBadResponseError("The catalog reported errors for this request.")
        if envelope.data is None:
            raise CatalogBadResponseError("The catalog returned no data.")
        return envelope.data

    def _product(self, raw: Any) -> CatalogProduct:
        try:
            # JSON-mode validation: strict JSON types (true is not 1, "100" is not 100), verified by tests.
            return _to_domain(_Product.model_validate_json(json.dumps(raw)))
        except ValidationError:
            raise CatalogBadResponseError("The catalog returned an invalid product.") from None

    async def search_products(
        self, *, text: str | None, category: Category | None, color: str | None, limit: int
    ) -> list[CatalogProduct]:
        variables = {"filter": {"text": text, "category": category, "color": color}, "first": limit}
        data = await self._execute("SearchProducts", SEARCH_PRODUCTS, variables)
        raw = data.get("products")
        if not isinstance(raw, list) or len(raw) > limit:
            raise CatalogBadResponseError("The catalog returned an unexpected product list.")
        products = [self._product(p) for p in raw]
        if category is not None and any(p.category != category for p in products):
            raise CatalogBadResponseError("The catalog returned products outside the requested category.")
        return products

    async def get_product(self, code: str) -> CatalogProduct:
        raw = (await self._execute("ProductByCode", PRODUCT_BY_CODE, {"code": code})).get("product")
        if raw is None:
            raise ProductNotFoundError(f"Product {code} was not found in the catalog.")
        product = self._product(raw)
        if product.code != code:
            raise CatalogBadResponseError("The catalog returned a different product than requested.")
        return product

    async def get_product_by_sku(self, sku: str) -> CatalogProduct:
        raw = (await self._execute("ProductBySku", PRODUCT_BY_SKU, {"sku": sku})).get("productBySku")
        if raw is None:
            raise CatalogSkuNotFoundError(f"SKU {sku} was not found in the catalog.")
        product = self._product(raw)
        if all(v.sku != sku for v in product.variants):
            raise CatalogBadResponseError("The catalog returned a product without the requested SKU.")
        return product
