"""Background jobs against real PostgreSQL (and a real Redis for the lock): spec 5, FR-5-1..5-3."""

import asyncio
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import redis.asyncio as aioredis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from testcontainers.core.container import DockerContainer
from testcontainers.core.wait_strategies import LogMessageWaitStrategy

from promoops.db.models import IntegrationCheck, JobExecution, OperationalAlert
from promoops.errors import DomainError
from promoops.inventory.service import InventoryService
from promoops.monitoring.jobs import JobRunner, Jobs, RedisJobLock, TransientJobError, sync_alerts
from promoops.monitoring.rules import AlertCandidate, IntegrationResult

pytestmark = pytest.mark.docker

NOW = datetime(2026, 12, 11, 15, 0, tzinfo=UTC)


class MemoryLock:
    def __init__(self) -> None:
        self.held: dict[str, str] = {}
        self.released: list[str] = []

    async def acquire(self, name: str, ttl_seconds: int) -> str | None:
        if name in self.held:
            return None
        self.held[name] = token = uuid.uuid4().hex
        return token

    async def release(self, name: str, token: str) -> None:
        if self.held.get(name) == token:
            del self.held[name]
            self.released.append(name)


class UpstreamDown(DomainError):
    code = "ERP_UNAVAILABLE"
    audit_outcome = "upstream_error"


class BadRequest(DomainError):
    code = "INVALID_ARGUMENT"


def candidate(key: str, kind: str = "LOW_STOCK", severity: str = "WARNING") -> AlertCandidate:
    return AlertCandidate(kind=kind, severity=severity, dedupe_key=key, subject=key, message=f"{key} alert")  # type: ignore[arg-type]


async def job_rows(sessions: async_sessionmaker[AsyncSession], name: str) -> list[JobExecution]:
    async with sessions() as s:
        stmt = select(JobExecution).where(JobExecution.job_name == name).order_by(JobExecution.started_at)
        return list((await s.execute(stmt)).scalars().all())


async def alerts_of(sessions: async_sessionmaker[AsyncSession], job: str) -> dict[str, OperationalAlert]:
    async with sessions() as s:
        rows = (await s.execute(select(OperationalAlert).where(OperationalAlert.source_job == job))).scalars()
        return {a.dedupe_key: a for a in rows}


# ------------------------------------------------------------------------------------------------ JobRunner


async def test_successful_run_is_recorded_and_lock_released(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    lock, name = MemoryLock(), f"test_ok_{uuid.uuid4().hex[:8]}"

    async def body() -> dict[str, Any]:
        return {"scanned": 3}

    outcome = await JobRunner(session_factory, lock).run(name, body, task_id="task-1")
    assert (outcome.status, outcome.summary) == ("SUCCEEDED", {"scanned": 3})
    [row] = await job_rows(session_factory, name)
    assert (row.status, row.task_id, row.summary) == ("SUCCEEDED", "task-1", {"scanned": 3})
    assert row.finished_at is not None and row.duration_ms is not None
    assert lock.held == {} and lock.released == [name]


async def test_concurrent_run_is_skipped_not_doubled(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    lock, name = MemoryLock(), f"test_lock_{uuid.uuid4().hex[:8]}"
    await lock.acquire(name, 60)  # another worker holds it
    ran = False

    async def body() -> dict[str, Any]:
        nonlocal ran
        ran = True
        return {}

    outcome = await JobRunner(session_factory, lock).run(name, body)
    assert outcome.status == "SKIPPED_LOCKED" and not ran
    assert [r.status for r in await job_rows(session_factory, name)] == ["SKIPPED_LOCKED"]


async def test_upstream_failure_is_recorded_then_raised_for_retry(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    lock, name = MemoryLock(), f"test_retry_{uuid.uuid4().hex[:8]}"

    async def body() -> dict[str, Any]:
        raise UpstreamDown("ERP timed out")

    with pytest.raises(TransientJobError) as info:
        await JobRunner(session_factory, lock).run(name, body)
    assert info.value.code == "ERP_UNAVAILABLE"
    [row] = await job_rows(session_factory, name)
    assert (row.status, row.error_code) == ("FAILED", "ERP_UNAVAILABLE")
    assert lock.held == {}  # a retry can take the lock again


@pytest.mark.parametrize(
    ("exc", "code"), [(BadRequest("no"), "INVALID_ARGUMENT"), (RuntimeError("bug"), "INTERNAL_ERROR")]
)
async def test_permanent_failures_are_recorded_and_not_retried(
    session_factory: async_sessionmaker[AsyncSession], exc: Exception, code: str
) -> None:
    lock, name = MemoryLock(), f"test_fail_{uuid.uuid4().hex[:8]}"

    async def body() -> dict[str, Any]:
        raise exc

    outcome = await JobRunner(session_factory, lock).run(name, body)
    assert (outcome.status, outcome.error_code) == ("FAILED", code)
    [row] = await job_rows(session_factory, name)
    assert (row.status, row.error_code) == ("FAILED", code)
    assert lock.held == {}


# ---------------------------------------------------------------------------------------------- sync_alerts


async def test_sync_alerts_upserts_dedupes_and_resolves(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    job = f"test_sync_{uuid.uuid4().hex[:8]}"
    a, b = f"{job}:A", f"{job}:B"
    kinds = {"LOW_STOCK"}

    first = await sync_alerts(
        session_factory, source_job=job, kinds=kinds, candidates=[candidate(a), candidate(b)], now=NOW
    )
    assert first == {"alerts_open": 2, "alerts_resolved": 0}

    # Retried or repeated run: same alerts, no duplicates, first_seen kept, last_seen moves.
    later = NOW + timedelta(minutes=1)
    again = await sync_alerts(
        session_factory, source_job=job, kinds=kinds, candidates=[candidate(a), candidate(b)], now=later
    )
    assert again == {"alerts_open": 2, "alerts_resolved": 0}
    rows = await alerts_of(session_factory, job)
    assert len(rows) == 2
    assert rows[a].first_seen_at == NOW and rows[a].last_seen_at == later

    # B no longer observed: resolved, not deleted.
    resolved = await sync_alerts(
        session_factory,
        source_job=job,
        kinds=kinds,
        candidates=[candidate(a, severity="CRITICAL")],
        now=later,
    )
    assert resolved == {"alerts_open": 1, "alerts_resolved": 1}
    rows = await alerts_of(session_factory, job)
    assert (rows[b].status, rows[b].resolved_at) == ("RESOLVED", later)
    assert (rows[a].status, rows[a].severity) == ("OPEN", "CRITICAL")

    # B comes back: the same row reopens.
    await sync_alerts(
        session_factory, source_job=job, kinds=kinds, candidates=[candidate(a), candidate(b)], now=later
    )
    rows = await alerts_of(session_factory, job)
    assert len(rows) == 2 and rows[b].status == "OPEN" and rows[b].resolved_at is None

    # Nothing observed: everything of these kinds resolves.
    empty = await sync_alerts(session_factory, source_job=job, kinds=kinds, candidates=[], now=later)
    assert empty == {"alerts_open": 0, "alerts_resolved": 2}


async def test_sync_alerts_only_resolves_its_own_kinds(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    job = f"test_kinds_{uuid.uuid4().hex[:8]}"
    stale_key = f"{job}:stale"
    await sync_alerts(
        session_factory,
        source_job=job,
        kinds={"STALE_INVENTORY"},
        candidates=[candidate(stale_key, kind="STALE_INVENTORY", severity="INFO")],
        now=NOW,
    )
    await sync_alerts(session_factory, source_job=job, kinds={"LOW_STOCK"}, candidates=[], now=NOW)
    assert (await alerts_of(session_factory, job))[stale_key].status == "OPEN"


# ------------------------------------------------------------------------------------------- job bodies


class Unused:
    async def list_open_orders(self) -> Any:
        raise AssertionError("not used")

    async def list_shipment_exceptions(self, limit: int) -> Any:
        raise AssertionError("not used")

    async def run(self) -> Any:
        raise AssertionError("not used")


class Probes:
    def __init__(self, results: list[IntegrationResult]) -> None:
        self.results = results

    async def run_all(self) -> list[IntegrationResult]:
        return self.results


async def test_monitor_inventory_over_seeded_stock_is_safe_to_retry(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    inventory = InventoryService(session_factory, stale_after=timedelta(hours=24))
    jobs = Jobs(
        sessions=session_factory,
        inventory=inventory,
        orders=Unused(),
        shipments=Unused(),
        probes=Probes([]),
        reconciler=Unused(),
        clock=lambda: NOW,
    )
    first = await jobs.monitor_inventory()
    second = await jobs.monitor_inventory()
    assert first["low_stock"] >= 1 and first["levels_scanned"] >= 17
    assert second["alerts_open"] == first["alerts_open"] and second["alerts_resolved"] == 0
    rows = await alerts_of(session_factory, "monitor_inventory")
    # Seed fixture: BAG-600-RED at CHI-01 has nothing available to promise.
    red = rows["LOW_STOCK:BAG-600-RED:CHI-01"]
    assert (red.status, red.severity) == ("OPEN", "CRITICAL")
    async with session_factory() as s:
        dupes = (
            await s.execute(
                select(OperationalAlert.dedupe_key, func.count())
                .group_by(OperationalAlert.dedupe_key)
                .having(func.count() > 1)
            )
        ).all()
    assert dupes == []


async def test_check_integrations_records_history_and_keeps_last_success(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    name = f"test_sys_{uuid.uuid4().hex[:6]}"
    t1, t2 = NOW, NOW + timedelta(minutes=1)
    clock = iter([t1, t2])
    probes = Probes([IntegrationResult(name, "UP", 30, None)])
    jobs = Jobs(
        sessions=session_factory,
        inventory=Unused(),
        orders=Unused(),
        shipments=Unused(),  # type: ignore[arg-type]
        probes=probes,
        reconciler=Unused(),
        clock=lambda: next(clock),
    )
    await jobs.check_integrations()
    probes.results = [IntegrationResult(name, "DOWN", 5000, "TIMEOUT")]
    summary = await jobs.check_integrations()
    assert summary["down"] == 1
    async with session_factory() as s:
        rows = (
            (
                await s.execute(
                    select(IntegrationCheck)
                    .where(IntegrationCheck.integration == name)
                    .order_by(IntegrationCheck.checked_at)
                )
            )
            .scalars()
            .all()
        )
    assert [(r.status, r.last_success_at) for r in rows] == [("UP", t1), ("DOWN", t1)]
    alert = (await alerts_of(session_factory, "check_integrations"))[f"INTEGRATION:{name}"]
    assert (alert.kind, alert.status, alert.severity) == ("INTEGRATION_DOWN", "OPEN", "CRITICAL")


# ----------------------------------------------------------------------------------------- Redis job lock


@pytest.fixture(scope="module")
def redis_url() -> Iterator[str]:
    container = (
        DockerContainer("redis:7.4-alpine")
        .with_exposed_ports(6379)
        .waiting_for(LogMessageWaitStrategy("Ready to accept connections"))
    )
    with container:
        yield f"redis://{container.get_container_host_ip()}:{container.get_exposed_port(6379)}/0"


async def test_redis_lock_is_exclusive_and_owner_checked(redis_url: str) -> None:
    client = aioredis.from_url(redis_url)  # type: ignore[no-untyped-call]
    try:
        a, b = RedisJobLock(client), RedisJobLock(client)
        name = f"lock_{uuid.uuid4().hex[:8]}"
        token = await a.acquire(name, 30)
        assert token is not None
        assert await b.acquire(name, 30) is None
        await b.release(name, "not-the-owner")  # must not free someone else's lock
        assert await b.acquire(name, 30) is None
        await a.release(name, token)
        assert await b.acquire(name, 30) is not None
    finally:
        await client.aclose()


# ------------------------------------------------------------------------------- review R5 regressions


async def test_partial_scan_resolves_nothing(session_factory: async_sessionmaker[AsyncSession]) -> None:
    job = f"test_partial_{uuid.uuid4().hex[:8]}"
    a, b = f"{job}:A", f"{job}:B"
    await sync_alerts(
        session_factory, source_job=job, kinds={"LOW_STOCK"}, candidates=[candidate(a), candidate(b)], now=NOW
    )
    partial = await sync_alerts(
        session_factory,
        source_job=job,
        kinds={"LOW_STOCK"},
        candidates=[candidate(a)],
        now=NOW,
        complete=False,
    )
    assert partial == {"alerts_open": 1, "alerts_resolved": 0, "resolution_skipped": "truncated"}
    assert (await alerts_of(session_factory, job))[b].status == "OPEN"


async def test_reopened_alert_restarts_its_age(session_factory: async_sessionmaker[AsyncSession]) -> None:
    job = f"test_reopen_{uuid.uuid4().hex[:8]}"
    key = f"{job}:A"
    t0, t1, t2 = NOW, NOW + timedelta(hours=1), NOW + timedelta(hours=2)
    await sync_alerts(
        session_factory, source_job=job, kinds={"LOW_STOCK"}, candidates=[candidate(key)], now=t0
    )
    await sync_alerts(session_factory, source_job=job, kinds={"LOW_STOCK"}, candidates=[], now=t1)
    await sync_alerts(
        session_factory, source_job=job, kinds={"LOW_STOCK"}, candidates=[candidate(key)], now=t2
    )
    row = (await alerts_of(session_factory, job))[key]
    assert (row.status, row.first_seen_at, row.resolved_at) == ("OPEN", t2, None)
    # While it stays open, its age keeps counting from the reopening.
    await sync_alerts(
        session_factory,
        source_job=job,
        kinds={"LOW_STOCK"},
        candidates=[candidate(key)],
        now=t2 + timedelta(minutes=1),
    )
    assert (await alerts_of(session_factory, job))[key].first_seen_at == t2


async def test_run_is_cut_off_before_its_lock_expires(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    lock, name = MemoryLock(), f"test_slow_{uuid.uuid4().hex[:8]}"

    async def body() -> dict[str, Any]:
        await asyncio.sleep(5)
        return {}

    outcome = await JobRunner(session_factory, lock, lock_ttl_seconds=31).run(name, body)  # deadline 1 s
    assert (outcome.status, outcome.error_code) == ("FAILED", "TIME_LIMIT_EXCEEDED")
    assert lock.held == {}


async def test_abandoned_running_rows_are_closed(session_factory: async_sessionmaker[AsyncSession]) -> None:
    lock, name = MemoryLock(), f"test_dead_{uuid.uuid4().hex[:8]}"
    async with session_factory.begin() as s:
        s.add(JobExecution(job_name=name, status="RUNNING", started_at=NOW - timedelta(hours=1), summary={}))
        s.add(
            JobExecution(
                job_name="other_job", status="RUNNING", started_at=NOW - timedelta(hours=1), summary={}
            )
        )

    async def body() -> dict[str, Any]:
        return {}

    await JobRunner(session_factory, lock, clock=lambda: NOW).run(name, body)
    rows = await job_rows(session_factory, name)
    assert [(r.status, r.error_code) for r in rows] == [("FAILED", "ABANDONED"), ("SUCCEEDED", None)]
    assert [r.status for r in await job_rows(session_factory, "other_job")] == ["RUNNING"]


class DownOrders:
    async def list_open_orders(self) -> Any:
        raise UpstreamDown("ERP timed out")


async def test_erp_down_keeps_existing_order_alerts_open(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    key = f"ORDER_DELAYED:PO-{uuid.uuid4().hex[:6]}"
    await sync_alerts(
        session_factory,
        source_job="monitor_orders",
        kinds={"ORDER_DELAYED"},
        candidates=[candidate(key, kind="ORDER_DELAYED")],
        now=NOW,
    )
    jobs = Jobs(
        sessions=session_factory,
        inventory=Unused(),
        orders=DownOrders(),
        shipments=Unused(),  # type: ignore[arg-type]
        probes=Probes([]),
        reconciler=Unused(),
        clock=lambda: NOW,
    )
    with pytest.raises(TransientJobError):
        await JobRunner(session_factory, MemoryLock()).run("monitor_orders", jobs.body("monitor_orders"))
    assert (await alerts_of(session_factory, "monitor_orders"))[key].status == "OPEN"


class TruncatedOrders:
    async def list_open_orders(self) -> Any:
        from promoops.orders.schemas import OpenOrdersResult

        return OpenOrdersResult(
            as_of_business_date=NOW.date(),
            orders=[],
            orders_scanned=2000,
            truncated=True,
            source_system="legacy-erp-soap",
            retrieved_at=NOW,
        )


async def test_truncated_order_scan_skips_resolution(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    key = f"ORDER_DELAYED:PO-{uuid.uuid4().hex[:6]}"
    await sync_alerts(
        session_factory,
        source_job="monitor_orders",
        kinds={"ORDER_DELAYED"},
        candidates=[candidate(key, kind="ORDER_DELAYED")],
        now=NOW,
    )
    jobs = Jobs(
        sessions=session_factory,
        inventory=Unused(),
        orders=TruncatedOrders(),
        shipments=Unused(),  # type: ignore[arg-type]
        probes=Probes([]),
        reconciler=Unused(),
        clock=lambda: NOW,
    )
    summary = await jobs.monitor_orders()
    assert summary["resolution_skipped"] == "truncated" and summary["truncated"] is True
    assert (await alerts_of(session_factory, "monitor_orders"))[key].status == "OPEN"
