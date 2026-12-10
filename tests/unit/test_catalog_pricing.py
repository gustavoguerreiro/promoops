"""Deterministic pricing rules (AC2c-02)."""

from decimal import Decimal

import pytest

from promoops.catalog.domain import (
    CatalogProduct,
    CatalogSkuNotFoundError,
    CatalogVariant,
    DecorationMethod,
    DecorationNotAvailableError,
    PriceTier,
    QuantityBelowMinimumError,
    ShippingAttributes,
    price_product,
)
from promoops.errors import InvalidArgumentError

D = Decimal
SP = DecorationMethod("SP", "Screen print", ("FRONT", "BACK", "WRAP"), 4, D("50.00"), D("0.25"), 5)
LE = DecorationMethod("LE", "Laser engraving", ("FRONT", "BACK"), 1, D("45.00"), D("0.85"), 6)
BOTTLE = CatalogProduct(
    code="WB-100", name="Bottle", category="DRINKWARE", description="", minimum_quantity=100,
    variants=(CatalogVariant("WB-100-BLUE", "Blue", None, True), CatalogVariant("WB-100-RED", "Red", None, False)),
    price_tiers=tuple(PriceTier(q, D(p)) for q, p in ((100, "6.95"), (250, "6.10"), (500, "5.45"), (1000, "4.85"),
                                                     (2500, "4.40"), (5000, "3.95"))),
    currency="USD", decorations=(SP, LE), imprint_areas=(), pricing_version="v1",
    shipping=ShippingAttributes(24, D("22.0")),
)  # fmt: skip


def price(
    qty: int, method: str = "SP", colors: int = 1, locations: int = 1, sku: str = "WB-100-BLUE"
) -> object:
    return price_product(
        BOTTLE,
        sku=sku,
        quantity=qty,
        decoration_method_code=method,
        imprint_colors=colors,
        locations=locations,
    )


def test_primary_scenario_2000_bottles_one_color_screen_print() -> None:
    p = price(2000)
    assert (p.tier_min_quantity, p.unit_price) == (1000, D("4.85"))  # type: ignore[attr-defined]
    assert p.product_subtotal == D("9700.00")  # type: ignore[attr-defined]
    assert p.setup_total == D("50.00") and p.run_charge_total == D("500.00")  # type: ignore[attr-defined]
    assert p.grand_total == D("10250.00") and p.decorated_unit_price == D("5.1250")  # type: ignore[attr-defined]
    assert p.production_business_days == 5  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("qty", "tier"), [(100, 100), (249, 100), (250, 250), (999, 500), (1000, 1000), (99999, 5000)]
)
def test_tier_boundaries(qty: int, tier: int) -> None:
    assert price(qty).tier_min_quantity == tier  # type: ignore[attr-defined]


def test_setup_and_run_scale_with_colors_and_locations() -> None:
    p = price(500, colors=3, locations=2)
    assert p.setup_total == D("300.00")  # 50 x 3 colours x 2 locations  # type: ignore[attr-defined]
    assert p.run_charge_total == D("750.00")  # 0.25 x 6 impressions x 500  # type: ignore[attr-defined]


def _single_tier(unit: str, setup: str = "0.00", run: str = "0.00") -> CatalogProduct:
    method = DecorationMethod("SP", "Screen print", ("FRONT",), 4, D(setup), D(run), 5)
    return CatalogProduct(**{**BOTTLE.__dict__, "minimum_quantity": 1, "price_tiers": (PriceTier(1, D(unit)),),
                             "decorations": (method,)})  # fmt: skip


def _p(product: CatalogProduct, qty: int) -> object:
    return price_product(
        product, sku="WB-100-BLUE", quantity=qty, decoration_method_code="SP", imprint_colors=1, locations=1
    )


def test_product_subtotal_rounds_ties_half_up() -> None:
    """Regression for review R2c-02: 1.0125 x 2 = 2.025 is an exact tie -> 2.03 (HALF_EVEN would give 2.02)."""
    assert _p(_single_tier("1.0125"), 2).product_subtotal == D("2.03")  # type: ignore[attr-defined]


def test_run_charge_rounds_ties_half_up() -> None:
    assert _p(_single_tier("1.00", run="0.0125"), 2).run_charge_total == D("0.03")  # type: ignore[attr-defined]


def test_decorated_unit_price_rounds_ties_half_up() -> None:
    """10250.10 / 2000 = 5.12505 exactly -> 5.1251 (HALF_EVEN would give 5.1250)."""
    product = _single_tier("4.85", setup="50.10", run="0.25")
    priced = _p(product, 2000)
    assert priced.grand_total == D("10250.10")  # type: ignore[attr-defined]
    assert priced.decorated_unit_price == D("5.1251")  # type: ignore[attr-defined]


def test_locations_are_bounded_per_product() -> None:
    """Regression for review R2c-01: a method's locations come per product (1 here)."""
    with pytest.raises(InvalidArgumentError, match="location"):
        price_product(_single_tier("1.00"), sku="WB-100-BLUE", quantity=10, decoration_method_code="SP",
                      imprint_colors=1, locations=2)  # fmt: skip


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"qty": 99}, QuantityBelowMinimumError),
        ({"qty": 500, "method": "PD"}, DecorationNotAvailableError),
        ({"qty": 500, "method": "LE", "colors": 2}, InvalidArgumentError),
        ({"qty": 500, "locations": 4}, InvalidArgumentError),
        ({"qty": 500, "sku": "WB-100-RED"}, CatalogSkuNotFoundError),  # inactive
        ({"qty": 500, "sku": "MUG-200-WHT"}, CatalogSkuNotFoundError),  # other product
    ],
)
def test_rejections(kwargs: dict[str, object], error: type[Exception]) -> None:
    with pytest.raises(error):
        price(**kwargs)  # type: ignore[arg-type]
