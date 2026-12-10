"""Catalog domain: price-list records and deterministic product pricing (spec 2c, FR-2c-5). Pure, no I/O.

Pricing rules (all Decimal, half-up rounding to cents per line):
  product subtotal = tier unit price x quantity, where the tier is the highest break <= quantity
  setup total      = setup charge per colour x colours x locations        (one-off)
  run total        = run charge per unit per colour x colours x locations x quantity
  grand total      = product subtotal + setup total + run total
  decorated unit   = grand total / quantity, rounded half-up to 4 decimals (industry convention)
This is a price *breakdown*, not a binding quote: quotes with expiry and approval arrive in Phase 3/4.
"""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from promoops.errors import DomainError, InvalidArgumentError

CENT = Decimal("0.01")
UNIT_PRECISION = Decimal("0.0001")


class ProductNotFoundError(DomainError):
    code = "PRODUCT_NOT_FOUND"


class CatalogSkuNotFoundError(DomainError):
    code = "SKU_NOT_FOUND"


class DecorationNotAvailableError(DomainError):
    code = "DECORATION_NOT_AVAILABLE"


class QuantityBelowMinimumError(DomainError):
    code = "QUANTITY_BELOW_MINIMUM"


@dataclass(frozen=True)
class CatalogVariant:
    sku: str
    color: str
    size: str | None
    active: bool


@dataclass(frozen=True)
class PriceTier:
    min_quantity: int
    unit_price: Decimal


@dataclass(frozen=True)
class DecorationMethod:
    code: str
    name: str
    locations: tuple[str, ...]
    max_colors: int
    setup_charge_per_color: Decimal
    run_charge_per_unit_per_color: Decimal
    production_business_days: int


@dataclass(frozen=True)
class ShippingAttributes:
    """Master carton data used to quote freight (spec 3, FR-3-12)."""

    units_per_carton: int
    carton_weight_lb: Decimal


@dataclass(frozen=True)
class CatalogProduct:
    code: str
    name: str
    category: str
    description: str
    minimum_quantity: int
    variants: tuple[CatalogVariant, ...]
    price_tiers: tuple[PriceTier, ...]  # strictly ascending by min_quantity (validated at the boundary)
    currency: str
    decorations: tuple[DecorationMethod, ...]
    imprint_areas: tuple[str, ...]
    pricing_version: str
    shipping: ShippingAttributes


@dataclass(frozen=True)
class PriceBreakdown:
    sku: str
    product_code: str
    quantity: int
    currency: str
    tier_min_quantity: int
    unit_price: Decimal
    product_subtotal: Decimal
    decoration_method_code: str
    imprint_colors: int
    locations: int
    setup_total: Decimal
    run_charge_total: Decimal
    grand_total: Decimal
    decorated_unit_price: Decimal
    production_business_days: int
    pricing_version: str


def _cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def price_product(
    product: CatalogProduct,
    *,
    sku: str,
    quantity: int,
    decoration_method_code: str,
    imprint_colors: int,
    locations: int,
) -> PriceBreakdown:
    variant = next((v for v in product.variants if v.sku == sku), None)
    if variant is None or not variant.active:
        raise CatalogSkuNotFoundError(f"SKU {sku} is not an active variant of {product.code}.")
    if quantity < product.minimum_quantity:
        raise QuantityBelowMinimumError(
            f"Minimum order for {product.code} is {product.minimum_quantity} units (requested {quantity})."
        )
    method = next((d for d in product.decorations if d.code == decoration_method_code), None)
    if method is None:
        available = ", ".join(d.code for d in product.decorations) or "none"
        raise DecorationNotAvailableError(
            f"{decoration_method_code} is not offered on {product.code} (available: {available})."
        )
    if imprint_colors > method.max_colors:
        raise InvalidArgumentError(f"{method.name} allows at most {method.max_colors} colour(s).")
    if locations > len(method.locations):
        raise InvalidArgumentError(f"{method.name} allows at most {len(method.locations)} location(s).")

    tier = max((t for t in product.price_tiers if t.min_quantity <= quantity), key=lambda t: t.min_quantity)
    product_subtotal = _cents(tier.unit_price * quantity)
    impressions = imprint_colors * locations
    setup_total = _cents(method.setup_charge_per_color * impressions)
    run_total = _cents(method.run_charge_per_unit_per_color * impressions * quantity)
    grand_total = product_subtotal + setup_total + run_total
    return PriceBreakdown(
        sku=sku,
        product_code=product.code,
        quantity=quantity,
        currency=product.currency,
        tier_min_quantity=tier.min_quantity,
        unit_price=tier.unit_price,
        product_subtotal=product_subtotal,
        decoration_method_code=method.code,
        imprint_colors=imprint_colors,
        locations=locations,
        setup_total=setup_total,
        run_charge_total=run_total,
        grand_total=grand_total,
        decorated_unit_price=(grand_total / quantity).quantize(UNIT_PRECISION, rounding=ROUND_HALF_UP),
        production_business_days=method.production_business_days,
        pricing_version=product.pricing_version,
    )
