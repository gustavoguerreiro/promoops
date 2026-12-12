"""Background jobs (spec 5, FR-5-1..5-3): records, locking, alert sync and the job bodies.

Every job:
- takes a Redis lock (one instance at a time; a concurrent start is recorded SKIPPED_LOCKED);
- records a `job_executions` row (RUNNING, then SUCCEEDED or FAILED with a stable error code);
- has idempotent effects: alerts are upserted by dedupe key, and resolved only after a *successful* run
  (a failed upstream call never resolves alerts it could not re-check).
"""

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import case, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops import telemetry
from promoops.db.models import IntegrationCheck, JobExecution, OperationalAlert
from promoops.errors import DomainError
from promoops.monitoring.rules import (
    AlertCandidate,
    IntegrationResult,
    integration_alerts,
    inventory_alerts,
    order_alerts,
    shipment_alerts,
)

logger = logging.getLogger(__name__)

JOB_NAMES = (
    "monitor_inventory",
    "monitor_orders",
    "monitor_shipments",
    "check_integrations",
    "reconcile_executions",
)


# Per-job lock TTLs: each run is cut off DEADLINE_MARGIN_SECONDS before its lock can expire.
DEADLINE_MARGIN_SECONDS = 30
LOCK_TTL_SECONDS = {name: 300 for name in JOB_NAMES} | {"reconcile_executions": 900}
SHIPMENT_SCAN_LIMIT = 100


def _utcnow() -> datetime:
    return datetime.now(UTC)


class TransientJobError(Exception):
    """An upstream dependency failed: the task may be retried with backoff."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class JobLock(Protocol):
    async def acquire(self, name: str, ttl_seconds: int) -> str | None: ...

    async def release(self, name: str, token: str) -> None: ...


class RedisJobLock:
    """SET NX PX lock with a compare-and-delete release, so a lock that expired and was taken by another
    worker is never released by the old holder."""

    _RELEASE = (
        "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end"
    )

    def __init__(self, redis: Any) -> None:
        self._redis = redis

    async def acquire(self, name: str, ttl_seconds: int) -> str | None:
        token = uuid.uuid4().hex
        ok = await self._redis.set(f"promoops:job-lock:{name}", token, nx=True, px=ttl_seconds * 1000)
        return token if ok else None

    async def release(self, name: str, token: str) -> None:
        await self._redis.eval(self._RELEASE, 1, f"promoops:job-lock:{name}", token)


@dataclass(frozen=True)
class JobOutcome:
    job_name: str
    status: str
    error_code: str | None
    summary: dict[str, Any]


class JobRunner:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        lock: JobLock,
        *,
        clock: Callable[[], datetime] = _utcnow,
        lock_ttl_seconds: int = 300,
    ) -> None:
        if lock_ttl_seconds <= DEADLINE_MARGIN_SECONDS:
            raise ValueError("lock TTL must exceed the deadline margin")
        self._sessions = sessions
        self._lock = lock
        self._clock = clock
        self._ttl = lock_ttl_seconds

    async def run(
        self, job_name: str, body: Callable[[], Awaitable[dict[str, Any]]], *, task_id: str | None = None
    ) -> JobOutcome:
        started = self._clock()
        token = await self._lock.acquire(job_name, self._ttl)
        if token is None:
            await self._record(job_name, task_id, "SKIPPED_LOCKED", started, None, {}, finished=started)
            telemetry.record_job(job_name, "SKIPPED_LOCKED", None)
            return JobOutcome(job_name, "SKIPPED_LOCKED", None, {})
        await self._close_abandoned(job_name, started)
        record_id = await self._record(job_name, task_id, "RUNNING", started, None, {})
        perf = time.perf_counter()
        status, code, summary = "SUCCEEDED", None, {}
        try:
            # The run must end before its lock can expire, or a second instance could start (review R5-02).
            async with asyncio.timeout(self._ttl - DEADLINE_MARGIN_SECONDS):
                summary = await body()
        except TimeoutError:
            status, code = "FAILED", "TIME_LIMIT_EXCEEDED"
        except DomainError as exc:
            status, code = "FAILED", exc.code
            if exc.audit_outcome == "upstream_error":
                raise TransientJobError(exc.code) from exc
        except Exception:
            logger.exception("job_failed", extra={"job": job_name})
            status, code = "FAILED", "INTERNAL_ERROR"
        finally:
            await self._finish(record_id, status, code, summary, int((time.perf_counter() - perf) * 1000))
            telemetry.record_job(job_name, status, time.perf_counter() - perf)
            await self._lock.release(job_name, token)
            logger.info("job_finished", extra={"job": job_name, "status": status, "error_code": code})
        return JobOutcome(job_name, status, code, summary)

    async def _close_abandoned(self, job_name: str, now: datetime) -> None:
        """A RUNNING row older than the lock TTL belongs to a run whose worker died (review R5-09): no live
        run can be that old, because every run ends within its deadline."""
        async with self._sessions.begin() as session:
            await session.execute(
                update(JobExecution)
                .where(
                    JobExecution.job_name == job_name,
                    JobExecution.status == "RUNNING",
                    JobExecution.started_at < now - timedelta(seconds=self._ttl),
                )
                .values(status="FAILED", error_code="ABANDONED", finished_at=now)
            )

    async def _record(
        self,
        job_name: str,
        task_id: str | None,
        status: str,
        started: datetime,
        code: str | None,
        summary: dict[str, Any],
        *,
        finished: datetime | None = None,
    ) -> uuid.UUID:
        row = JobExecution(
            job_name=job_name,
            task_id=task_id,
            status=status,
            started_at=started,
            finished_at=finished,
            duration_ms=0 if finished else None,
            error_code=code,
            summary=summary,
        )
        async with self._sessions.begin() as session:
            session.add(row)
        return row.id

    async def _finish(
        self, record_id: uuid.UUID, status: str, code: str | None, summary: dict[str, Any], duration_ms: int
    ) -> None:
        async with self._sessions.begin() as session:
            await session.execute(
                update(JobExecution)
                .where(JobExecution.id == record_id)
                .values(
                    status=status,
                    error_code=code,
                    summary=summary,
                    finished_at=self._clock(),
                    duration_ms=duration_ms,
                )
            )


async def sync_alerts(
    sessions: async_sessionmaker[AsyncSession],
    *,
    source_job: str,
    kinds: Collection[str],
    candidates: Sequence[AlertCandidate],
    now: datetime,
    complete: bool = True,
) -> dict[str, Any]:
    """Upsert current alerts; resolve open alerts of these kinds that the run no longer sees.

    Resolution needs a complete scan: if the source was truncated, an unseen alert may simply lie past
    the cap, so nothing is resolved (review R5-01)."""
    keys = {c.dedupe_key for c in candidates}
    async with sessions.begin() as session:
        for c in candidates:
            values = {
                "kind": c.kind,
                "severity": c.severity,
                "subject": c.subject,
                "message": c.message,
                "details": c.details,
                "status": "OPEN",
                "source_job": source_job,
                "last_seen_at": now,
                "resolved_at": None,
            }
            # A resolved alert that comes back is a new occurrence: its age restarts (review R5-14).
            reopened = {
                "first_seen_at": case(
                    (OperationalAlert.status == "RESOLVED", now), else_=OperationalAlert.first_seen_at
                )
            }
            await session.execute(
                insert(OperationalAlert)
                .values(id=uuid.uuid4(), dedupe_key=c.dedupe_key, first_seen_at=now, **values)
                .on_conflict_do_update(index_elements=["dedupe_key"], set_={**values, **reopened})
            )
        if not complete:
            return {"alerts_open": len(candidates), "alerts_resolved": 0, "resolution_skipped": "truncated"}
        stale = select(OperationalAlert.id).where(
            OperationalAlert.source_job == source_job,
            OperationalAlert.kind.in_(list(kinds)),
            OperationalAlert.status == "OPEN",
        )
        if keys:
            stale = stale.where(OperationalAlert.dedupe_key.not_in(keys))
        resolved = (
            (
                await session.execute(
                    update(OperationalAlert)
                    .where(OperationalAlert.id.in_(stale.scalar_subquery()))
                    .values(status="RESOLVED", resolved_at=now)
                    .returning(OperationalAlert.id)
                )
            )
            .scalars()
            .all()
        )
    return {"alerts_open": len(candidates), "alerts_resolved": len(resolved)}


# ---------------------------------------------------------------------------------------------- job bodies


class InventorySource(Protocol):
    async def list_levels(
        self,
        *,
        search: str | None = None,
        warehouse_code: str | None = None,
        low_stock_only: bool = False,
        limit: int = 200,
    ) -> Any: ...


class OrdersSource(Protocol):
    async def list_open_orders(self) -> Any: ...


class ShipmentsSource(Protocol):
    async def list_shipment_exceptions(self, limit: int) -> Any: ...


class IntegrationProbe(Protocol):
    async def run_all(self) -> list[IntegrationResult]: ...


class ReconcilerLike(Protocol):
    async def run(self) -> Any: ...


@dataclass
class Jobs:
    sessions: async_sessionmaker[AsyncSession]
    inventory: InventorySource
    orders: OrdersSource
    shipments: ShipmentsSource
    probes: IntegrationProbe
    reconciler: ReconcilerLike
    clock: Callable[[], datetime] = _utcnow

    async def monitor_inventory(self) -> dict[str, Any]:
        result = await self.inventory.list_levels(limit=5000)
        candidates = inventory_alerts(result.levels)
        synced = await sync_alerts(
            self.sessions,
            source_job="monitor_inventory",
            kinds={"LOW_STOCK", "STALE_INVENTORY"},
            candidates=candidates,
            now=self.clock(),
            complete=not result.truncated,
        )
        return {
            "levels_scanned": len(result.levels),
            "low_stock": sum(c.kind == "LOW_STOCK" for c in candidates),
            "stale": sum(c.kind == "STALE_INVENTORY" for c in candidates),
            **synced,
        }

    async def monitor_orders(self) -> dict[str, Any]:
        result = await self.orders.list_open_orders()
        candidates = order_alerts(result.orders)
        synced = await sync_alerts(
            self.sessions,
            source_job="monitor_orders",
            kinds={"ORDER_DELAYED", "ORDER_AT_RISK"},
            candidates=candidates,
            now=self.clock(),
            complete=not result.truncated,
        )
        return {
            "open_orders": result.orders_scanned,
            "delayed": sum(o.is_delayed for o in result.orders),
            "at_risk": sum(o.at_risk for o in result.orders),
            "truncated": result.truncated,
            "retrieved_at": result.retrieved_at.isoformat(),
            **synced,
        }

    async def monitor_shipments(self) -> dict[str, Any]:
        result = await self.shipments.list_shipment_exceptions(SHIPMENT_SCAN_LIMIT)
        candidates = shipment_alerts(result.shipments)
        synced = await sync_alerts(
            self.sessions,
            source_job="monitor_shipments",
            kinds={"SHIPMENT_EXCEPTION"},
            candidates=candidates,
            now=self.clock(),
            # The carrier has no "more" flag: a full page may hide further exceptions.
            complete=len(result.shipments) < SHIPMENT_SCAN_LIMIT,
        )
        return {"exceptions": len(result.shipments), **synced}

    async def check_integrations(self) -> dict[str, Any]:
        now = self.clock()
        results = await self.probes.run_all()
        async with self.sessions.begin() as session:
            for r in results:
                previous = (
                    await session.execute(
                        select(IntegrationCheck.last_success_at)
                        .where(IntegrationCheck.integration == r.integration)
                        .order_by(IntegrationCheck.checked_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                session.add(
                    IntegrationCheck(
                        integration=r.integration,
                        status=r.status,
                        latency_ms=r.latency_ms,
                        error_code=r.error_code,
                        checked_at=now,
                        last_success_at=now if r.status != "DOWN" else previous,
                    )
                )
        synced = await sync_alerts(
            self.sessions,
            source_job="check_integrations",
            kinds={"INTEGRATION_DOWN", "INTEGRATION_DEGRADED"},
            candidates=integration_alerts(results),
            now=now,
        )
        return {
            "checked": len(results),
            "down": sum(r.status == "DOWN" for r in results),
            "degraded": sum(r.status == "DEGRADED" for r in results),
            **synced,
        }

    async def reconcile_executions(self) -> dict[str, Any]:
        report = await self.reconciler.run()
        return dict(asdict(report))

    def body(self, job_name: str) -> Callable[[], Awaitable[dict[str, Any]]]:
        if job_name not in JOB_NAMES:
            raise ValueError(f"unknown job {job_name}")
        fn: Callable[[], Awaitable[dict[str, Any]]] = getattr(self, job_name)
        return fn
