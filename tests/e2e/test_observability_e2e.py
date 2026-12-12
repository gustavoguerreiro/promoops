"""Observability stack E2E (spec 6a, AC6a-02/03). Needs `make obs-up` (Prometheus, Jaeger, Grafana and
tracing on); skipped with a reason otherwise."""

import base64
import datetime as dt
import json
import os
import re
import time
from typing import Any

import httpx
import pytest

pytestmark = pytest.mark.e2e

PROMETHEUS = "http://127.0.0.1:9090"
JAEGER = "http://127.0.0.1:16686"
GRAFANA = "http://127.0.0.1:3000"
API = "http://localhost:8000"
TOKEN_URL = "http://localhost:8180/realms/promoops/protocol/openid-connect/token"
SERVICES = {
    "promoops-api",
    "promoops-inventory-mcp",
    "promoops-orders-mcp",
    "promoops-logistics-mcp",
    "promoops-catalog-mcp",
}


def _up(url: str) -> bool:
    try:
        return httpx.get(url, timeout=2).status_code < 500
    except httpx.HTTPError:
        return False


@pytest.fixture(scope="module", autouse=True)
def stack() -> None:
    if not (_up(f"{PROMETHEUS}/-/ready") and _up(f"{JAEGER}/api/v3/services")):
        pytest.skip("observability profile not running (make obs-up)")


@pytest.fixture(scope="module")
def agent_run() -> dict[str, Any]:
    token = httpx.post(
        TOKEN_URL,
        data={
            "grant_type": "password",
            "username": "rita.rep",
            "password": os.environ["DEMO_USERS_PASSWORD"],
            "scope": "agent:run orders:read",
        },
        auth=("promoops-e2e-login", os.environ["E2E_LOGIN_CLIENT_SECRET"]),
    ).json()["access_token"]
    started = dt.datetime.now(dt.UTC)
    resp = httpx.post(
        f"{API}/api/v1/agent/runs",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "question": "Can we ship 2,000 customized blue water bottles to Miami within 10 business days?"
        },
        timeout=120,
    )
    assert resp.status_code == 200
    httpx.get(f"{API}/api/v1/orders", headers={"Authorization": "Bearer not-a-token"})  # one auth failure
    time.sleep(20)  # one scrape interval plus the span exporter's batch delay
    return {"started": started, "run": resp.json()}


def _query(expr: str) -> list[dict[str, Any]]:
    data: list[dict[str, Any]] = httpx.get(f"{PROMETHEUS}/api/v1/query", params={"query": expr}).json()[
        "data"
    ]["result"]
    return data


def test_every_service_is_scraped() -> None:
    targets = httpx.get(f"{PROMETHEUS}/api/v1/targets").json()["data"]["activeTargets"]
    promoops = {t["labels"]["instance"]: t["health"] for t in targets if t["labels"]["job"] == "promoops"}
    assert set(promoops) == {
        "api:9464",
        "inventory-mcp:9464",
        "orders-mcp:9464",
        "logistics-mcp:9464",
        "catalog-mcp:9464",
        "worker:9464",
    }
    assert set(promoops.values()) == {"up"}


@pytest.mark.parametrize(
    "family",
    [
        "promoops_http_requests_total",
        "promoops_mcp_tool_invocations_total",
        "promoops_integration_calls_total",
        "promoops_auth_failures_total",
        "promoops_job_runs_total",
        "promoops_pending_approvals",
        "promoops_agent_runs_total",
        "promoops_llm_tokens_total",
        "promoops_llm_estimated_cost_usd_total",
    ],
)
def test_metric_families_have_data(agent_run: dict[str, Any], family: str) -> None:
    # Job metrics appear after beat's first scheduled run (every 60 s), which may not have happened yet
    # right after a restart; everything else was produced by the fixture's own requests.
    deadline = time.monotonic() + (100 if family == "promoops_job_runs_total" else 0)
    while not _query(f"count({family})") and time.monotonic() < deadline:
        time.sleep(5)
    assert _query(f"count({family})"), f"no series for {family}"


def test_agent_run_is_one_distributed_trace(agent_run: dict[str, Any]) -> None:
    now = dt.datetime.now(dt.UTC)
    data = httpx.get(
        f"{JAEGER}/api/v3/traces",
        params={
            "query.service_name": "promoops-api",
            "query.operation_name": "POST /api/v1/agent/runs",
            "query.start_time_min": agent_run["started"].strftime("%Y-%m-%dT%H:%M:%SZ"),
            "query.start_time_max": (now + dt.timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "query.search_depth": "5",
        },
    ).json()
    traces: dict[str, dict[str, set[str]]] = {}
    for rs in data["result"]["resourceSpans"]:
        service = next(
            a["value"]["stringValue"] for a in rs["resource"]["attributes"] if a["key"] == "service.name"
        )
        for ss in rs["scopeSpans"]:
            for span in ss["spans"]:
                t = traces.setdefault(span["traceId"], {"services": set(), "names": set()})
                t["services"].add(service)
                t["names"].add(span["name"])
    assert any(
        t["services"] >= SERVICES and {"agent.run", "agent.model_turn", "mcp.tool"} <= t["names"]
        for t in traces.values()
    ), traces


def test_traces_carry_no_payloads(agent_run: dict[str, Any]) -> None:
    raw = httpx.get(
        f"{JAEGER}/api/v3/traces",
        params={
            "query.service_name": "promoops-api",
            "query.start_time_min": agent_run["started"].strftime("%Y-%m-%dT%H:%M:%SZ"),
            "query.start_time_max": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "query.search_depth": "20",
        },
    ).text
    assert "water bottles to Miami" not in raw  # the question
    assert "Bearer " not in raw and "eyJ" not in raw  # tokens


def test_grafana_dashboard_is_provisioned() -> None:
    password = os.environ["GRAFANA_ADMIN_PASSWORD"]
    auth = "Basic " + base64.b64encode(f"admin:{password}".encode()).decode()
    dash = httpx.get(f"{GRAFANA}/api/dashboards/uid/promoops-ops", headers={"Authorization": auth}).json()
    panels = [p for p in dash["dashboard"]["panels"] if p["type"] != "row"]
    exprs = " ".join(t["expr"] for p in panels for t in p["targets"])
    assert len(panels) >= 20
    for family in (
        "http_requests",
        "mcp_tool",
        "integration_call",
        "auth_failures",
        "cache_requests",
        "job_runs",
        "pending_approvals",
        "llm_tokens",
        "llm_estimated_cost",
        "agent_runs",
    ):
        assert f"promoops_{family}" in exprs
    assert httpx.get(f"{GRAFANA}/api/dashboards/uid/promoops-ops").status_code == 401  # no anonymous access


def _grafana_auth() -> dict[str, str]:
    password = os.environ["GRAFANA_ADMIN_PASSWORD"]
    return {"Authorization": "Basic " + base64.b64encode(f"admin:{password}".encode()).decode()}


def test_every_dashboard_expression_evaluates(agent_run: dict[str, Any]) -> None:
    dash = httpx.get(f"{GRAFANA}/api/dashboards/uid/promoops-ops", headers=_grafana_auth()).json()[
        "dashboard"
    ]
    for panel in dash["panels"]:
        for target in panel.get("targets", []):
            body = httpx.get(f"{PROMETHEUS}/api/v1/query", params={"query": target["expr"]}).json()
            assert body["status"] == "success", (panel["title"], target["expr"], body)
    # The per-job panels must split by job (the `job` label collision of review R6a-01 collapsed them).
    by_job = _query("sum by (job_name) (promoops_job_runs_total)")
    assert {s["metric"].get("job_name") for s in by_job} >= {"monitor_inventory", "monitor_orders"}


IDENTIFIER = re.compile(
    r"PO-\d|PZ\d{6}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|\bC\d{4}\b"
)
FORBIDDEN_KEYS = {
    "http.target",
    "http.url",
    "url.full",
    "url.query",
    "http.user_agent",
    "user_agent.original",
    "net.peer.ip",
    "client.address",
}


def test_no_service_exports_identifiers_urls_or_exception_text(agent_run: dict[str, Any]) -> None:
    services = httpx.get(f"{JAEGER}/api/v3/services").json()["services"]
    window = {
        "query.start_time_min": agent_run["started"].strftime("%Y-%m-%dT%H:%M:%SZ"),
        "query.start_time_max": (dt.datetime.now(dt.UTC) + dt.timedelta(minutes=1)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
        "query.search_depth": "20",
    }
    checked = 0
    for service in (s for s in services if s.startswith("promoops-")):
        data = httpx.get(f"{JAEGER}/api/v3/traces", params={"query.service_name": service, **window}).json()
        for rs in data.get("result", {}).get("resourceSpans", []):
            for ss in rs["scopeSpans"]:
                for span in ss["spans"]:
                    checked += 1
                    assert not IDENTIFIER.search(span["name"]), (service, span["name"])
                    for attr in span.get("attributes", []):
                        assert attr["key"] not in FORBIDDEN_KEYS, (service, span["name"], attr["key"])
                        assert not IDENTIFIER.search(json.dumps(attr["value"])), (service, span["name"], attr)
                    assert all(e.get("name") != "exception" for e in span.get("events", [])), (
                        service,
                        span["name"],
                    )
                    assert not span.get("status", {}).get("message"), (service, span["name"])
    assert checked > 50
