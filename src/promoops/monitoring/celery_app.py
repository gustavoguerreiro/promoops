"""Celery worker and beat for background jobs (spec 5, FR-5-1).

    celery -A promoops.monitoring.celery_app worker --loglevel=INFO
    celery -A promoops.monitoring.celery_app beat

Each task is a thin shell: it runs one async job through JobRunner (lock, record, idempotent effects).
Transient upstream failures are retried with exponential backoff (max 3); anything else is recorded as
FAILED and surfaces in the dashboard. Recovery is re-running the task (or waiting for the next beat):
every job is idempotent. See the runbook in specs/features/5-background-and-dashboard.md §9.
"""

import asyncio
from typing import Any

import redis.asyncio as aioredis
from celery import Celery, Task

from promoops.config import get_settings
from promoops.log import configure_logging
from promoops.monitoring.jobs import JOB_NAMES, LOCK_TTL_SECONDS, JobRunner, RedisJobLock, TransientJobError
from promoops.monitoring.wiring import job_dependencies

settings = get_settings()
app = Celery("promoops", broker=settings.redis_url, backend=None)
app.conf.update(
    # Ack after the run, and re-queue if the worker process is killed mid-run: jobs are idempotent and
    # locked, so a re-delivered task is safe (review R5-09).
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_default_queue="promoops-jobs",
    worker_hijack_root_logger=False,
    broker_connection_retry_on_startup=True,
    beat_schedule={
        **{
            f"{name}-schedule": {
                "task": f"promoops.jobs.{name}",
                "schedule": float(settings.monitor_interval_seconds),
                # A tick nobody ran in time is dropped, not replayed: no backlog after a worker outage.
                "options": {"expires": float(settings.monitor_interval_seconds)},
            }
            for name in JOB_NAMES
            if name != "reconcile_executions"
        },
        "reconcile_executions-schedule": {
            "task": "promoops.jobs.reconcile_executions",
            "schedule": float(settings.reconcile_interval_seconds),
            "options": {"expires": float(settings.reconcile_interval_seconds)},
        },
    },
)


@app.on_after_configure.connect
def _logging(**_: Any) -> None:
    configure_logging(settings.log_level)


async def _run(job_name: str, task_id: str | None) -> dict[str, Any]:
    client = aioredis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2)
    try:
        async with job_dependencies(settings) as jobs:
            runner = JobRunner(
                jobs.sessions, RedisJobLock(client), lock_ttl_seconds=LOCK_TTL_SECONDS[job_name]
            )
            outcome = await runner.run(job_name, jobs.body(job_name), task_id=task_id)
        return {"job": outcome.job_name, "status": outcome.status, "error_code": outcome.error_code}
    finally:
        await client.aclose()


def _make_task(job_name: str) -> Task:
    @app.task(
        name=f"promoops.jobs.{job_name}",
        bind=True,
        autoretry_for=(TransientJobError,),
        retry_backoff=5,
        retry_backoff_max=60,
        retry_jitter=True,
        max_retries=3,
        # Backstop only: JobRunner ends the run 30 s before the lock expires; this kills a stuck process.
        time_limit=LOCK_TTL_SECONDS[job_name],
    )
    def task(self: Task) -> dict[str, Any]:
        return asyncio.run(_run(job_name, self.request.id))

    return task


TASKS = {name: _make_task(name) for name in JOB_NAMES}
