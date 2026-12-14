"""Values returned by the batched dashboard queries of spec 7a (review R7A-04): the plans were measured for
speed in docs/performance/DATABASE.md; these tests pin down what they return."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops.dashboard.queries import DashboardQueries
from promoops.db.models import IntegrationCheck, JobExecution

pytestmark = pytest.mark.docker

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def job(name: str, status: str, minutes: int) -> JobExecution:
    started = T0 + timedelta(minutes=minutes)
    return JobExecution(id=uuid.uuid4(), job_name=name, task_id=None, status=status, started_at=started,
                        finished_at=started + timedelta(seconds=1), duration_ms=1000, error_code=None,
                        summary={"minute": minutes})  # fmt: skip


async def test_latest_jobs_per_name_with_and_without_the_success_filter(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    a, b, never = (f"t7a_{uuid.uuid4().hex[:8]}_{n}" for n in "abc")
    async with session_factory.begin() as s:
        # For each job: an older success, then a newer failure.
        s.add_all([job(a, "SUCCEEDED", 1), job(a, "FAILED", 5), job(b, "SUCCEEDED", 2), job(b, "FAILED", 3)])
        s.add_all([job(a, "SUCCEEDED", 0)])  # an even older success must not win
    q = DashboardQueries(session_factory)
    succeeded = await q.latest_jobs([a, b, never], succeeded_only=True)
    latest = await q.latest_jobs([a, b, never], succeeded_only=False)
    assert {n: (j.status, j.summary["minute"]) for n, j in succeeded.items()} == {
        a: ("SUCCEEDED", 1),
        b: ("SUCCEEDED", 2),
    }
    assert {n: (j.status, j.summary["minute"]) for n, j in latest.items()} == {
        a: ("FAILED", 5),
        b: ("FAILED", 3),
    }
    assert await q.latest_jobs([], succeeded_only=False) == {}


async def test_integrations_return_the_newest_checks_of_every_integration(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    names = [f"t7a_{uuid.uuid4().hex[:8]}_{n}" for n in range(3)]
    async with session_factory.begin() as s:
        for i, name in enumerate(names):
            for minute in range(15):  # more than the history kept per integration
                down = minute == 14 and i == 1  # the newest check of the second integration is DOWN
                s.add(IntegrationCheck(id=uuid.uuid4(), integration=name, status="DOWN" if down else "UP",
                                       latency_ms=minute, error_code="X" if down else None,
                                       checked_at=T0 + timedelta(minutes=minute),
                                       last_success_at=T0 + timedelta(minutes=13 if down else minute)))  # fmt: skip
    views = {v.integration: v for v in await DashboardQueries(session_factory).integrations(history=12)}
    assert set(names) <= set(views)
    for i, name in enumerate(names):
        view = views[name]
        assert [r["latency_ms"] for r in view.recent] == list(range(14, 2, -1))  # 12 newest, newest first
        assert view.checked_at == T0 + timedelta(minutes=14)
        assert view.status == ("DOWN" if i == 1 else "UP")
    assert views[names[1]].error_code == "X" and views[names[1]].last_success_at == T0 + timedelta(minutes=13)
    single = {v.integration: v for v in await DashboardQueries(session_factory).integrations(history=1)}
    assert [len(single[n].recent) for n in names] == [1, 1, 1]
