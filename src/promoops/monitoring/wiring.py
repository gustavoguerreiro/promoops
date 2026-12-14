"""Builds the background-job dependencies from Settings (spec 5). Shared by the Celery worker and the API's
read-through caches, so every client is configured exactly like its MCP server."""

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx

from promoops.catalog import asset_registry
from promoops.config import Settings
from promoops.db.session import create_engine, create_session_factory
from promoops.errors import DomainError
from promoops.integrations.carrier import CarrierClient
from promoops.integrations.catalog import CatalogClient
from promoops.integrations.legacy_erp import LegacyErpClient
from promoops.integrations.object_storage import ObjectStorage
from promoops.integrations.resilience import RetryPolicy
from promoops.inventory.service import InventoryService
from promoops.logistics.calendar import BusinessCalendar
from promoops.logistics.service import LogisticsService
from promoops.monitoring.jobs import Jobs
from promoops.monitoring.rules import IntegrationResult
from promoops.orders.service import OrdersService
from promoops.purchasing.execution import Reconciler

DEGRADED_AFTER_MS = 1500
PROBE_TIMEOUT_SECONDS = 5.0


@dataclass
class IntegrationProbes:
    checks: dict[str, Callable[[], Awaitable[Any]]]

    async def _one(self, name: str, check: Callable[[], Awaitable[Any]]) -> IntegrationResult:
        started = time.perf_counter()
        try:
            async with asyncio.timeout(PROBE_TIMEOUT_SECONDS):
                await check()
        except DomainError as exc:
            return IntegrationResult(name, "DOWN", int((time.perf_counter() - started) * 1000), exc.code)
        except TimeoutError:
            return IntegrationResult(name, "DOWN", int((time.perf_counter() - started) * 1000), "TIMEOUT")
        except Exception as exc:  # noqa: BLE001 - a probe reports, it never raises
            return IntegrationResult(
                name, "DOWN", int((time.perf_counter() - started) * 1000), type(exc).__name__
            )
        latency = int((time.perf_counter() - started) * 1000)
        return IntegrationResult(name, "DEGRADED" if latency > DEGRADED_AFTER_MS else "UP", latency, None)

    async def run_all(self) -> list[IntegrationResult]:
        # Sequential on purpose: run concurrently, any synchronous stretch in one client (e.g. zeep
        # parsing its WSDL on first use) is counted as latency for every probe and marks them all
        # DEGRADED. Five probes with bounded timeouts still finish well inside the schedule interval.
        return [await self._one(n, c) for n, c in sorted(self.checks.items())]


def erp_client(settings: Settings) -> LegacyErpClient:
    return LegacyErpClient(
        wsdl_path=Path(settings.erp_wsdl_path),
        endpoint_url=settings.erp_endpoint_url,
        username=settings.erp_username,
        password=settings.erp_password,
        timeout_seconds=settings.erp_timeout_seconds,
        retry=RetryPolicy(max_retries=settings.erp_max_retries),
        erp_time_zone=settings.erp_time_zone,
    )


def carrier_client(settings: Settings) -> CarrierClient:
    return CarrierClient(
        base_url=settings.carrier_base_url,
        api_key=settings.carrier_api_key,
        timeout_seconds=settings.carrier_timeout_seconds,
        retry=RetryPolicy(max_retries=settings.carrier_max_retries),
        max_retry_after_seconds=settings.carrier_max_retry_after_seconds,
    )


@asynccontextmanager
async def job_dependencies(settings: Settings) -> AsyncIterator[Jobs]:
    engine = create_engine(settings.database_url.get_secret_value(), pool_size=3)
    sessions = create_session_factory(engine)
    erp, carrier = erp_client(settings), carrier_client(settings)
    catalog = CatalogClient(
        endpoint_url=settings.catalog_graphql_url,
        api_key=settings.catalog_api_key,
        timeout_seconds=settings.catalog_timeout_seconds,
        retry=RetryPolicy(max_retries=settings.catalog_max_retries),
    )
    storage = ObjectStorage(
        internal_endpoint=settings.storage_internal_endpoint,
        public_endpoint=settings.storage_public_endpoint,
        access_key=settings.storage_access_key,
        secret_key=settings.storage_secret_key,
        bucket=settings.storage_bucket,
        region=settings.storage_region,
    )
    calendar = BusinessCalendar.with_holidays(settings.business_holidays)
    probe_asset = asset_registry.ASSETS[0].object_key

    async def identity() -> None:
        async with httpx.AsyncClient(timeout=PROBE_TIMEOUT_SECONDS, trust_env=False) as http:
            (await http.get(settings.oidc_jwks_url)).raise_for_status()

    async def object_storage() -> None:
        if await storage.head(probe_asset) is None:
            raise LookupError("probe asset missing")

    probes = IntegrationProbes(
        {
            "legacy_erp": lambda: erp.get_open_orders_page(1, 1),
            "carrier_api": lambda: carrier.list_shipments(status="EXCEPTION", limit=1),
            "catalog_graphql": lambda: catalog.search_products(text=None, category=None, color=None, limit=1),
            "object_storage": object_storage,
            "identity_provider": identity,
        }
    )
    try:
        yield Jobs(
            sessions=sessions,
            inventory=InventoryService(
                sessions, stale_after=timedelta(hours=settings.inventory_stale_after_hours)
            ),
            orders=OrdersService(erp, business_time_zone=settings.business_time_zone),
            shipments=LogisticsService(
                sessions, carrier, calendar=calendar, business_time_zone=settings.business_time_zone
            ),
            probes=probes,
            reconciler=Reconciler(sessions, erp),
        )
    finally:
        await erp.aclose()
        await carrier.aclose()
        await catalog.aclose()
        await engine.dispose()
