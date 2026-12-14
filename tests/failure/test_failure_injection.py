"""Failure injection against the running Compose stack (spec 7a, FR-7a-1).

Each test stops a real container, checks the documented degraded behaviour, restarts it and checks recovery.
Run with `make test-failure` (marker `failure`): it disrupts the stack for a few minutes.
"""

import os
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import pytest

pytestmark = pytest.mark.failure

API = "http://localhost:8000"
TOKEN_URL = "http://localhost:8180/realms/promoops/protocol/openid-connect/token"
SCOPES = "agent:run inventory:read orders:read logistics:read orders:approve audit:read"


def compose(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed arguments
        ["docker", "compose", *args],  # noqa: S607 - the docker CLI on PATH
        capture_output=True,
        encoding="utf-8",
        timeout=300,
        check=True,
    )


@contextmanager
def stopped(service: str) -> Iterator[None]:
    compose("stop", service)
    try:
        yield
    finally:
        compose("up", "-d", "--wait", service)


def token(user: str = "olivia.ops") -> str:
    resp = httpx.post(
        TOKEN_URL,
        data={
            "grant_type": "password",
            "username": user,
            "password": os.environ["DEMO_USERS_PASSWORD"],
            "scope": SCOPES,
        },
        auth=("promoops-e2e-login", os.environ["E2E_LOGIN_CLIENT_SECRET"]),
        timeout=10,
    )
    resp.raise_for_status()
    access: str = resp.json()["access_token"]
    return access


def flush_cache(fragment: str) -> None:
    """Order details are cached for 60 s; a cached 200 would hide the outage (review R7A-08)."""
    compose("exec", "-T", "redis", "sh", "-c",
            f"redis-cli --scan --pattern '*{fragment}*' | xargs -r redis-cli del")  # fmt: skip


def run_job(job: str) -> None:
    compose(
        "exec",
        "-T",
        "worker",
        "env",
        "-u",
        "PROMETHEUS_MULTIPROC_DIR",
        "celery",
        "-A",
        "promoops.monitoring.celery_app",
        "call",
        f"promoops.jobs.{job}",
    )


def wait_for(check: Any, timeout: float = 60, every: float = 3) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        value = check()
        if value or time.monotonic() > deadline:
            return value
        time.sleep(every)


@pytest.fixture(scope="module", autouse=True)
def stack() -> Iterator[None]:
    try:
        httpx.get(f"{API}/health/ready", timeout=3).raise_for_status()
    except httpx.HTTPError:
        # Under `make test-failure` a missing stack is a failure, not a silent pass (review R7A-08).
        if os.environ.get("PROMOOPS_REQUIRE_STACK") == "1":
            pytest.fail("Compose stack not running (make up && make seed)")
        pytest.skip("Compose stack not running (make up && make seed)")
    yield
    # Whatever happened, leave every service running and healthy.
    compose("up", "-d", "--wait")


def test_erp_outage_is_contained_detected_and_recovered() -> None:
    headers = {"Authorization": f"Bearer {token()}"}
    with stopped("legacy-erp"):
        flush_cache("PO-10246")  # the read below must reach the ERP, not an earlier cache entry
        resp = httpx.get(f"{API}/api/v1/orders/PO-10246", headers=headers, timeout=30)
        assert resp.status_code == 503 and resp.json()["title"] in {
            "ERP_UNAVAILABLE",
            "ERP_TIMEOUT",
            "UPSTREAM_TIMEOUT",
        }
        # Everything not backed by the ERP keeps working.
        inv = httpx.get(f"{API}/api/v1/inventory/levels", headers=headers, timeout=10)
        assert inv.status_code == 200 and inv.json()["levels"]
        # The integration check detects it and raises an operational alert.
        run_job("check_integrations")

        def erp_down() -> bool:
            checks = httpx.get(f"{API}/api/v1/integrations", headers=headers).json()
            return any(c["integration"] == "legacy_erp" and c["status"] == "DOWN" for c in checks)

        assert wait_for(erp_down)
        alerts = httpx.get(f"{API}/api/v1/alerts", headers=headers).json()
        assert any(a["kind"] == "INTEGRATION_DOWN" and a["subject"] == "legacy_erp" for a in alerts)
    # Recovery: reads work again and the next check resolves the alert.
    assert wait_for(
        lambda: httpx.get(f"{API}/api/v1/orders/PO-10246", headers=headers, timeout=30).status_code == 200
    )
    run_job("check_integrations")

    def resolved() -> bool:
        alerts = httpx.get(f"{API}/api/v1/alerts", headers=headers).json()
        return not any(a["kind"] == "INTEGRATION_DOWN" and a["subject"] == "legacy_erp" for a in alerts)

    assert wait_for(resolved)


def test_carrier_outage_gives_an_honest_partial_answer_and_no_quote() -> None:
    headers = {"Authorization": f"Bearer {token('rita.rep')}"}
    question = "Can we ship 2,000 customized blue water bottles to Miami within 10 business days?"
    with stopped("carrier-sim"):
        resp = httpx.post(
            f"{API}/api/v1/agent/runs", headers=headers, json={"question": question}, timeout=180
        )
        assert resp.status_code == 200
        run = resp.json()
        # logistics-mcp is up; its carrier is not. The run completes and says so, and nothing is quoted
        # (review R7A-08: no vacuous assertions). `unavailable_servers` lists only servers the agent could
        # not connect to, so it stays empty here.
        assert run["status"] == "completed", run["status"]
        assert run["quotes"] == []
        assert "Nothing was quoted" in run["answer"]
        stored = httpx.get(f"{API}/api/v1/agent/runs/{run['run_id']}", headers=headers).json()
        steps = {s["name"]: (s["outcome"], s["error_code"]) for s in stored["steps"]}
        assert steps["logistics.calculate_shipping_cost"][0] == "tool_error"
        assert steps["logistics.calculate_shipping_cost"][1] in {"CARRIER_TIMEOUT", "CARRIER_UNAVAILABLE"}
        assert steps["quoting__prepare_fulfillment_quote"] == ("tool_error", "QUOTE_DEPENDENCY_FAILED")
        assert steps["inventory.check_stock_availability"][0] == "success"  # the rest kept working
    resp = httpx.post(f"{API}/api/v1/agent/runs", headers=headers, json={"question": question}, timeout=180)
    assert resp.json()["quotes"] and resp.json()["quotes"][0]["quote_id"]  # recovered


def test_redis_outage_bypasses_the_cache() -> None:
    headers = {"Authorization": f"Bearer {token()}"}
    with stopped("redis"):
        started = time.monotonic()
        orders = httpx.get(f"{API}/api/v1/orders", headers=headers, timeout=60)
        assert orders.status_code == 200 and orders.json()["orders_scanned"] >= 38
        assert time.monotonic() - started < 30  # short Redis timeouts: no hang
        assert httpx.get(f"{API}/api/v1/overview", headers=headers).status_code == 200
    assert httpx.get(f"{API}/api/v1/orders", headers=headers, timeout=60).status_code == 200


def test_identity_provider_outage_keeps_issued_tokens_valid() -> None:
    issued = token()
    # One authenticated call first, so the API has fetched the signing keys before the outage (R7A-08).
    assert (
        httpx.get(f"{API}/api/v1/me", headers={"Authorization": f"Bearer {issued}"}, timeout=10).status_code
        == 200
    )
    with stopped("keycloak"):
        # Keys are cached: a valid token issued before the outage still works...
        me = httpx.get(f"{API}/api/v1/me", headers={"Authorization": f"Bearer {issued}"}, timeout=10)
        assert me.status_code == 200
        # ...but nobody can log in.
        with pytest.raises(httpx.HTTPError):
            token()
    assert wait_for(lambda: _can_login(), timeout=120)


def _can_login() -> bool:
    try:
        return bool(token())
    except httpx.HTTPError:
        return False


def test_database_outage_flips_readiness_not_liveness() -> None:
    with stopped("postgres"):
        assert wait_for(lambda: httpx.get(f"{API}/health/ready", timeout=5).status_code == 503, timeout=30)
        assert httpx.get(f"{API}/health/live", timeout=5).status_code == 200
    assert wait_for(lambda: httpx.get(f"{API}/health/ready", timeout=5).status_code == 200, timeout=60)
