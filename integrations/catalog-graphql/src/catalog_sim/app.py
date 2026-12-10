"""Simulated product catalog GraphQL service (spec 2c). Strawberry schema with server-side abuse limits.

Fault injection (simulation only, spec 2c §8) is keyed on reserved search texts.
"""

import asyncio
import hmac
import json
from dataclasses import dataclass
from enum import Enum
from typing import Any

import strawberry
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route
from strawberry.asgi import GraphQL
from strawberry.extensions import DisableIntrospection, MaxAliasesLimiter, MaxTokensLimiter, QueryDepthLimiter

from catalog_sim import data

MAX_BODY_BYTES = 16 * 1024


@strawberry.enum
class Category(Enum):
    DRINKWARE = "DRINKWARE"
    WRITING = "WRITING"
    BAGS = "BAGS"


@strawberry.type
class VariantT:
    sku: str
    color: str
    size: str | None
    active: bool


@strawberry.type
class PriceTierT:
    min_quantity: int
    unit_price: str  # decimal string; clients must parse as Decimal
    currency: str


@strawberry.type
class DecorationT:
    code: str
    name: str
    locations: list[str]
    max_colors: int
    setup_charge_per_color: str
    run_charge_per_unit_per_color: str
    production_business_days: int


@strawberry.type
class ShippingT:
    units_per_carton: int
    carton_weight_lb: str  # decimal string, pounds


@strawberry.type
class ProductT:
    code: str
    name: str
    category: Category
    description: str
    minimum_quantity: int
    variants: list[VariantT]
    price_tiers: list[PriceTierT]
    decorations: list[DecorationT]
    imprint_areas: list[str]
    pricing_version: str
    shipping: ShippingT


@strawberry.input
class ProductFilter:
    text: str | None = None
    category: Category | None = None
    color: str | None = None


class SimulatedFieldError(Exception):
    pass


def to_graphql(p: data.Product, *, corrupt_price: bool = False) -> ProductT:
    tiers = [PriceTierT(min_quantity=q, unit_price=price, currency="USD") for q, price in p.price_tiers]
    if corrupt_price:
        tiers[0] = PriceTierT(
            min_quantity=tiers[0].min_quantity, unit_price="six ninety-five", currency="USD"
        )
    return ProductT(
        code=p.code,
        name=p.name,
        category=Category(p.category),
        description=p.description,
        minimum_quantity=p.minimum_quantity,
        variants=[VariantT(sku=v.sku, color=v.color, size=v.size, active=v.active) for v in p.variants],
        price_tiers=tiers,
        decorations=[
            DecorationT(
                code=d.code,
                name=d.name,
                locations=list(data.PRODUCT_DECORATION_LOCATIONS[(p.code, d.code)]),
                max_colors=d.max_colors,
                setup_charge_per_color=d.setup_per_color,
                run_charge_per_unit_per_color=d.run_per_unit_per_color,
                production_business_days=d.production_business_days,
            )
            for d in (data.DECORATIONS[c] for c in p.decorations)
        ],
        imprint_areas=list(p.imprint_areas),
        pricing_version=data.PRICING_VERSION,
        shipping=ShippingT(
            units_per_carton=data.SHIPPING[p.code][0], carton_weight_lb=data.SHIPPING[p.code][1]
        ),
    )


@strawberry.type
class Query:
    @strawberry.field
    def products(self, filter: ProductFilter, first: int = 10) -> list[ProductT]:
        if filter.text == "__partial":
            raise SimulatedFieldError("price service unavailable for one shard")
        corrupt = filter.text == "__badtype"
        text = (filter.text or "").lower() if not corrupt else ""
        matches = []
        for p in data.PRODUCTS:
            if filter.category is not None and p.category != filter.category.value:
                continue
            haystack = f"{p.name} {p.code} {p.category} {' '.join(v.color for v in p.variants)}".lower()
            if text and not all(word in haystack for word in text.split()):
                continue
            if filter.color and not any(v.color.lower() == filter.color.lower() for v in p.variants):
                continue
            matches.append(to_graphql(p, corrupt_price=corrupt))
        return matches[: max(0, min(first, 25))]

    @strawberry.field
    def product(self, code: str) -> ProductT | None:
        p = data.BY_CODE.get(code)
        return to_graphql(p) if p else None

    @strawberry.field
    def product_by_sku(self, sku: str) -> ProductT | None:
        p = data.BY_SKU.get(sku)
        return to_graphql(p) if p else None


@dataclass(frozen=True)
class SimConfig:
    api_key: str
    introspection: bool = False


def create_app(config: SimConfig) -> Starlette:
    # Factories, not instances: Strawberry builds fresh extensions per request (shared instances are
    # deprecated because they can leak per-request state between concurrent requests).
    extensions: list[Any] = [
        lambda: QueryDepthLimiter(max_depth=6),
        lambda: MaxAliasesLimiter(max_alias_count=10),
        lambda: MaxTokensLimiter(max_token_count=2000),
    ]
    if not config.introspection:
        extensions.append(DisableIntrospection)
    schema = strawberry.Schema(query=Query, extensions=extensions)
    graphql_app: Any = GraphQL(schema, graphql_ide=None, allow_queries_via_get=False)

    async def gateway(request: Request) -> Response:
        """API-key check and deterministic transport-level faults before the GraphQL engine runs."""
        scheme, _, presented = request.headers.get("authorization", "").partition(" ")
        if scheme != "Bearer":
            presented = ""
        if not hmac.compare_digest(presented.encode(), config.api_key.encode()):
            return JSONResponse({"errors": [{"message": "unauthorized"}]}, status_code=401)
        # Capped streaming read: never buffer more than the limit (same lesson as reviews R2a-07 / R2b-03).
        buffered = bytearray()
        async for chunk in request.stream():
            buffered += chunk
            if len(buffered) > MAX_BODY_BYTES:
                return JSONResponse({"errors": [{"message": "payload too large"}]}, status_code=413)
        body = bytes(buffered)
        try:
            text = str(json.loads(body).get("variables", {}).get("filter", {}).get("text") or "")
        except (ValueError, AttributeError):
            text = ""
        if text == "__fail500":
            return PlainTextResponse("Internal Server Error", status_code=500)
        if text == "__fail503":
            return PlainTextResponse("Service Unavailable", status_code=503)
        if text == "__slow":
            await asyncio.sleep(5)

        async def replay() -> dict[str, Any]:
            return {"type": "http.request", "body": body, "more_body": False}

        sent: list[dict[str, Any]] = []

        async def capture(message: dict[str, Any]) -> None:
            sent.append(message)

        await graphql_app(request.scope, replay, capture)
        start = next(m for m in sent if m["type"] == "http.response.start")
        payload = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
        return Response(payload, status_code=start["status"], headers={"content-type": "application/json"})

    async def health(_: Request) -> PlainTextResponse:
        return PlainTextResponse("ok")

    return Starlette(routes=[Route("/graphql", gateway, methods=["POST"]), Route("/health", health)])
