"""Catalog application service: GraphQL catalog data + deterministic pricing in our domain."""

from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Protocol

from promoops.catalog.domain import CatalogProduct, DecorationMethod, price_product
from promoops.catalog.schemas import (
    Category,
    DecorationOptionsResult,
    DecorationView,
    PriceBreakdownResult,
    PriceTierView,
    ProductDetailsResult,
    ProductSummary,
    SearchProductsResult,
    ShippingAttributesView,
    VariantView,
)

SOURCE_SYSTEM = "catalog-graphql"


class CatalogSource(Protocol):
    async def search_products(
        self, *, text: str | None, category: Category | None, color: str | None, limit: int
    ) -> list[CatalogProduct]: ...
    async def get_product(self, code: str) -> CatalogProduct: ...
    async def get_product_by_sku(self, sku: str) -> CatalogProduct: ...


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _decoration(d: DecorationMethod) -> DecorationView:
    return DecorationView(
        code=d.code,
        name=d.name,
        locations=list(d.locations),
        max_colors=d.max_colors,
        setup_charge_per_color=d.setup_charge_per_color,
        run_charge_per_unit_per_color=d.run_charge_per_unit_per_color,
        production_business_days=d.production_business_days,
    )


class CatalogService:
    def __init__(self, source: CatalogSource, *, clock: Callable[[], datetime] = _utcnow) -> None:
        self._source = source
        self._clock = clock

    async def search_products(
        self, *, text: str | None, category: Category | None, color: str | None, limit: int
    ) -> SearchProductsResult:
        products = await self._source.search_products(text=text, category=category, color=color, limit=limit)
        summaries = [
            summary
            for summary in (
                ProductSummary(
                    product_code=p.code,
                    name=p.name,
                    category=p.category,  # validated as a Literal at the adapter boundary and by this model
                    minimum_quantity=p.minimum_quantity,
                    matching_variants=[
                        VariantView(sku=v.sku, color=v.color, size=v.size, active=v.active)
                        for v in p.variants
                        if v.active and (color is None or v.color.lower() == color.lower())
                    ],
                    price_from=min(t.unit_price for t in p.price_tiers),
                    currency=p.currency,
                )
                for p in products
            )
            # Only products that can actually be ordered in the requested colour (review R2c-08).
            if summary.matching_variants
        ]
        versions = {p.pricing_version for p in products}
        return SearchProductsResult(
            products=summaries,
            pricing_version=versions.pop() if len(versions) == 1 else None,
            source_system=SOURCE_SYSTEM,
            retrieved_at=self._clock(),
        )

    async def get_product_details(self, product_code: str) -> ProductDetailsResult:
        p = await self._source.get_product(product_code)
        return ProductDetailsResult(
            product_code=p.code,
            name=p.name,
            category=p.category,
            description=p.description,
            minimum_quantity=p.minimum_quantity,
            variants=[
                VariantView(sku=v.sku, color=v.color, size=v.size, active=v.active) for v in p.variants
            ],
            price_tiers=[
                PriceTierView(min_quantity=t.min_quantity, unit_price=t.unit_price) for t in p.price_tiers
            ],
            currency=p.currency,
            decoration_method_codes=[d.code for d in p.decorations],
            imprint_areas=list(p.imprint_areas),
            pricing_version=p.pricing_version,
            shipping=ShippingAttributesView(
                units_per_carton=p.shipping.units_per_carton, carton_weight_lb=p.shipping.carton_weight_lb
            ),
            source_system=SOURCE_SYSTEM,
            retrieved_at=self._clock(),
        )

    async def get_decoration_options(self, product_code: str) -> DecorationOptionsResult:
        p = await self._source.get_product(product_code)
        return DecorationOptionsResult(
            product_code=p.code,
            currency=p.currency,
            decorations=[_decoration(d) for d in p.decorations],
            pricing_version=p.pricing_version,
            source_system=SOURCE_SYSTEM,
            retrieved_at=self._clock(),
        )

    async def price_product(
        self, *, sku: str, quantity: int, decoration_method_code: str, imprint_colors: int, locations: int
    ) -> PriceBreakdownResult:
        product = await self._source.get_product_by_sku(sku)
        breakdown = price_product(
            product,
            sku=sku,
            quantity=quantity,
            decoration_method_code=decoration_method_code,
            imprint_colors=imprint_colors,
            locations=locations,
        )
        return PriceBreakdownResult(
            **asdict(breakdown),
            notes=[
                "Price breakdown from the current price list; not a binding quote.",
                "Freight is not included; use the logistics tools for shipping cost.",
            ],
            source_system=SOURCE_SYSTEM,
            retrieved_at=self._clock(),
        )
