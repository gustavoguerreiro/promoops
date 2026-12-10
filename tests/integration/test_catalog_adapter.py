"""GraphQL adapter against the real Strawberry simulator over HTTP (AC2c-01, AC2c-03). No Docker needed."""

import httpx
import pytest
from pydantic import SecretStr

from promoops.catalog.domain import CatalogSkuNotFoundError, ProductNotFoundError
from promoops.integrations.catalog import (
    CatalogBadResponseError,
    CatalogClient,
    CatalogError,
    CatalogTimeoutError,
    CatalogUnavailableError,
)
from promoops.integrations.resilience import RetryPolicy
from tests.conftest import CATALOG_TEST_KEY


class Counter:
    def __init__(self) -> None:
        self.requests = 0

    async def hook(self, _: httpx.Request) -> None:
        self.requests += 1


def make(url: str, timeout: float = 2.0) -> tuple[CatalogClient, Counter]:
    counter = Counter()

    async def no_sleep(_: float) -> None:
        return None

    c = CatalogClient(endpoint_url=url, api_key=SecretStr(CATALOG_TEST_KEY), timeout_seconds=timeout,
                      retry=RetryPolicy(max_retries=2), sleep=no_sleep,
                      http_client=httpx.AsyncClient(event_hooks={"request": [counter.hook]}))  # fmt: skip
    return c, counter


async def test_search_details_and_sku_lookup(catalog_url: str) -> None:
    c, _ = make(catalog_url)
    found = await c.search_products(text="water bottle", category="DRINKWARE", color="Blue", limit=5)
    assert [p.code for p in found] == ["WB-100"]
    product = await c.get_product("WB-100")
    assert product.minimum_quantity == 100 and product.currency == "USD"
    assert [t.min_quantity for t in product.price_tiers] == sorted(
        t.min_quantity for t in product.price_tiers
    )
    assert {d.code for d in product.decorations} == {"SP", "LE", "FC"}
    assert (await c.get_product_by_sku("TUM-500-NAVY")).code == "TUM-500"


async def test_not_found(catalog_url: str) -> None:
    c, _ = make(catalog_url)
    with pytest.raises(ProductNotFoundError):
        await c.get_product("XX-999")
    with pytest.raises(CatalogSkuNotFoundError):
        await c.get_product_by_sku("XX-999-A")


@pytest.mark.parametrize(
    ("text", "error", "requests"),
    [
        ("__fail500", CatalogError, 1),
        ("__fail503", CatalogUnavailableError, 3),
        ("__partial", CatalogBadResponseError, 1),  # data: null + errors -> never trusted
        ("__badtype", CatalogBadResponseError, 1),  # price not a decimal
    ],
)
async def test_failure_scenarios(catalog_url: str, text: str, error: type[Exception], requests: int) -> None:
    c, counter = make(catalog_url)
    with pytest.raises(error) as exc_info:
        await c.search_products(text=text, category=None, color=None, limit=5)
    assert type(exc_info.value) is error and counter.requests == requests


async def test_timeout(catalog_url: str) -> None:
    c, counter = make(catalog_url, timeout=0.3)
    with pytest.raises(CatalogTimeoutError):
        await c.search_products(text="__slow", category=None, color=None, limit=5)
    assert counter.requests == 3


@pytest.mark.parametrize(
    ("query", "fragment"),
    [
        ("{ __schema { types { name } } }", "introspection has been disabled"),
        ("{ " + " ".join(f'a{i}: product(code: "WB-100") {{ code }}' for i in range(20)) + " }", "aliases"),
        ('{ product(code: "WB-100") { ' + "code " * 2500 + "} }", "token"),
    ],
)
async def test_server_side_abuse_limits(catalog_url: str, query: str, fragment: str) -> None:
    """The simulator enforces limits even against clients that bypass our adapter (AC2c-01)."""
    async with httpx.AsyncClient() as http:
        resp = await http.post(
            catalog_url, json={"query": query}, headers={"Authorization": f"Bearer {CATALOG_TEST_KEY}"}
        )
    errors = resp.json().get("errors") or []
    assert errors and fragment.lower() in errors[0]["message"].lower()


async def test_wrong_key_rejected(catalog_url: str) -> None:
    async with httpx.AsyncClient() as http:
        resp = await http.post(catalog_url, json={"query": "{ product(code: \"WB-100\") { code } }"},
                               headers={"Authorization": "Bearer nope"})  # fmt: skip
    assert resp.status_code == 401


async def test_simulator_requires_bearer_scheme(catalog_url: str) -> None:
    async with httpx.AsyncClient() as http:
        resp = await http.post(catalog_url, json={"query": "{ product(code: \"WB-100\") { code } }"},
                               headers={"Authorization": CATALOG_TEST_KEY})  # fmt: skip
    assert resp.status_code == 401
