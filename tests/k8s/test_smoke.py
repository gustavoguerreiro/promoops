"""Kubernetes smoke tests (spec 6b, FR-6b-7): the platform as deployed to Kind by `make k8s-up`.

Every check goes through the published NodePorts (127.0.0.1 on the host) or `kubectl exec`, exactly as an
operator would; nothing is mocked.
"""

import json
import os
import subprocess
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

pytestmark = pytest.mark.k8s

NS = os.environ.get("PROMOOPS_K8S_NAMESPACE", "promoops-dev")
API = "http://localhost:18000"
WEB = "http://localhost:15180"
KEYCLOAK = "http://localhost:18180"
TOKEN_URL = f"{KEYCLOAK}/realms/promoops/protocol/openid-connect/token"
MCP = {"inventory-mcp": 18101, "orders-mcp": 18102, "logistics-mcp": 18103, "catalog-mcp": 18104}
KUBECTL = os.environ.get("KUBECTL", "kubectl")
# The scopes the dashboard requests; agent:run carries the promoops-api audience.
DASHBOARD_SCOPES = "agent:run inventory:read orders:read logistics:read orders:approve audit:read"


def kubectl(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed arguments
        [KUBECTL, "-n", NS, *args], capture_output=True, encoding="utf-8", timeout=120, check=check
    )


@pytest.fixture(scope="module", autouse=True)
def cluster() -> None:
    try:
        httpx.get(f"{API}/health/live", timeout=3)
    except httpx.HTTPError:
        pytest.skip("Kind deployment not reachable on 127.0.0.1:18000 (make k8s-up)")


@pytest.fixture(scope="module")
def mcp_ports() -> Iterator[dict[str, int]]:
    """The MCP servers are not published (review R6b-01): reach them as an operator would, by port-forward."""
    procs = [
        subprocess.Popen(  # noqa: S603 - fixed arguments
            [KUBECTL, "-n", NS, "port-forward", f"svc/{name}", f"{port}:{port - 10000}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for name, port in MCP.items()
    ]
    deadline = time.monotonic() + 30
    for port in MCP.values():
        while time.monotonic() < deadline:
            try:
                httpx.get(f"http://localhost:{port}/health/live", timeout=2)
                break
            except httpx.HTTPError:
                time.sleep(1)
    yield MCP
    for proc in procs:
        proc.terminate()


def token(user: str, scope: str) -> str:
    resp = httpx.post(
        TOKEN_URL,
        data={
            "grant_type": "password",
            "username": user,
            "password": os.environ["DEMO_USERS_PASSWORD"],
            "scope": scope,
        },
        auth=("promoops-e2e-login", os.environ["E2E_LOGIN_CLIENT_SECRET"]),
    )
    resp.raise_for_status()
    access: str = resp.json()["access_token"]
    return access


def test_every_deployment_is_available_and_jobs_completed() -> None:
    deployments = json.loads(kubectl("get", "deploy", "-o", "json").stdout)["items"]
    assert len(deployments) == 16
    unavailable = [
        d["metadata"]["name"]
        for d in deployments
        if d["status"].get("availableReplicas", 0) < d["spec"]["replicas"]
    ]
    assert unavailable == []
    jobs = json.loads(kubectl("get", "jobs", "-o", "json").stdout)["items"]
    names = {j["metadata"]["labels"]["app.kubernetes.io/name"]: j["status"].get("succeeded", 0) for j in jobs}
    assert names.get("migrate") == 1 and names.get("seed") == 1


def test_api_is_live_and_ready_with_its_database() -> None:
    assert httpx.get(f"{API}/health/live").json() == {"status": "ok"}
    ready = httpx.get(f"{API}/health/ready")
    assert ready.status_code == 200 and ready.json()["checks"]["database"] == "ok"


@pytest.mark.parametrize(("server", "port"), sorted(MCP.items()))
def test_mcp_servers_are_ready_and_protected(mcp_ports: dict[str, int], server: str, port: int) -> None:
    base = f"http://localhost:{port}"
    assert httpx.get(f"{base}/health/ready").json()["checks"]["database"] == "ok"
    meta = httpx.get(f"{base}/.well-known/oauth-protected-resource/mcp").json()
    assert meta["authorization_servers"] == [f"{KEYCLOAK}/realms/promoops"]
    anonymous = httpx.post(f"{base}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert anonymous.status_code == 401


def test_authentication_with_the_cluster_identity_provider() -> None:
    assert httpx.get(f"{API}/api/v1/me").status_code == 401
    me = httpx.get(
        f"{API}/api/v1/me", headers={"Authorization": f"Bearer {token('olivia.ops', DASHBOARD_SCOPES)}"}
    )
    assert me.status_code == 200 and me.json()["username"] == "olivia.ops"


def test_upstream_integrations_are_reachable_from_the_cluster() -> None:
    headers = {"Authorization": f"Bearer {token('olivia.ops', DASHBOARD_SCOPES)}"}
    # Only checks made by the pods running now count: the database outlives redeploys (review R6b-07).
    since = datetime.now(UTC) - timedelta(seconds=90)
    deadline = time.monotonic() + 150  # check_integrations runs every 60 s (beat)
    while True:
        checks = httpx.get(f"{API}/api/v1/integrations", headers=headers).json()
        fresh = [c for c in checks if datetime.fromisoformat(c["checked_at"]) >= since]
        status = {c["integration"]: c["status"] for c in fresh}
        if len(status) == 5 or time.monotonic() > deadline:
            break
        time.sleep(10)
    assert status == dict.fromkeys(
        ["carrier_api", "catalog_graphql", "identity_provider", "legacy_erp", "object_storage"], "UP"
    )
    orders = httpx.get(f"{API}/api/v1/orders", headers=headers)
    assert orders.status_code == 200 and orders.json()["orders_scanned"] >= 38  # read from the ERP simulator


def test_agent_run_end_to_end() -> None:
    resp = httpx.post(
        f"{API}/api/v1/agent/runs",
        headers={"Authorization": f"Bearer {token('rita.rep', 'agent:run')}"},
        json={
            "question": "Can we ship 2,000 customized blue water bottles to Miami within 10 business days?"
        },
        timeout=180,
    )
    run: dict[str, Any] = resp.json()
    assert resp.status_code == 200 and run["status"] == "completed", run
    assert run["unavailable_servers"] == {}
    assert run["quotes"] and run["quotes"][0]["verdict"] in {"FEASIBLE", "AT_RISK"}


def test_dashboard_is_served_with_its_csp() -> None:
    resp = httpx.get(f"{WEB}/orders")
    assert resp.status_code == 200
    assert (
        "connect-src 'self' http://localhost:18000 http://localhost:18180"
        in resp.headers["content-security-policy"]
    )


def _exec(deploy: str, *cmd: str) -> subprocess.CompletedProcess[str]:
    return kubectl("exec", f"deploy/{deploy}", "-c", deploy, "--", *cmd, check=False)


PROBE = "import sys,urllib.request; urllib.request.urlopen(sys.argv[1], timeout=4)"
TIMEOUT = ("timed out", "TimeoutError", "timeout")


def denied(result: subprocess.CompletedProcess[str]) -> bool:
    """Denied by the network (a timeout), not failed for any other reason (review R6b-06)."""
    return result.returncode != 0 and any(t in result.stderr for t in TIMEOUT)


def test_network_policies_allow_listed_flows_and_deny_the_rest() -> None:
    # The API may call an MCP server (positive control), but an MCP server may not call another.
    assert _exec("api", "python", "-c", PROBE, "http://inventory-mcp:8101/health/live").returncode == 0
    # Positive control from the same pod: a listed destination (its identity provider).
    assert (
        _exec("inventory-mcp", "python", "-c", PROBE, "http://keycloak:8080/realms/promoops").returncode == 0
    )
    assert denied(_exec("inventory-mcp", "python", "-c", PROBE, "http://orders-mcp:8102/health/live"))
    # The ERP database accepts only the ERP simulator (and the seed job), not the API.
    db = "import socket,sys; socket.create_connection((sys.argv[1], 5432), timeout=4)"
    assert _exec("legacy-erp", "python", "-c", db, "erp-db").returncode == 0
    assert denied(_exec("api", "python", "-c", db, "erp-db"))


def test_pods_outside_the_release_cannot_get_in() -> None:
    """Ingress default deny, proven from a pod in another namespace whose own egress is open (review R6b-01).
    The NodePort rule admits only addresses outside the pod network."""
    script = (
        "nc -z -w 4 kubernetes.default.svc 443 && echo CONTROL_OK; "
        f"for t in inventory-mcp.{NS}.svc:8101 api.{NS}.svc:8000 keycloak.{NS}.svc:8080 "
        f"object-storage.{NS}.svc:8333 postgres.{NS}.svc:5432; do "
        "nc -z -w 4 ${t%:*} ${t#*:} && echo OPEN:$t || echo CLOSED:$t; done"
    )
    out = subprocess.run(  # noqa: S603 - fixed arguments
        [
            KUBECTL,
            "-n",
            "default",
            "run",
            f"np-probe-{int(time.time())}",
            "--rm",
            "-i",
            "--restart=Never",
            "--image=alpine:3.25.0@sha256:69447917796609cfd4bc55d0e4989e311549510ca3c5ee4eb768e25dce5f78bc",
            "--command",
            "--",
            "sh",
            "-c",
            script,
        ],
        capture_output=True,
        encoding="utf-8",
        timeout=180,
        check=False,
    ).stdout
    assert "CONTROL_OK" in out, out  # the probe pod has working networking
    assert "OPEN:" not in out and out.count("CLOSED:") == 5, out


def test_pods_run_restricted() -> None:
    labels = json.loads(
        subprocess.run(  # noqa: S603
            [KUBECTL, "get", "namespace", NS, "-o", "json"], capture_output=True, encoding="utf-8", check=True
        ).stdout
    )["metadata"]["labels"]
    assert labels.get("pod-security.kubernetes.io/enforce") == "restricted"  # enforced at admission
    pods = json.loads(kubectl("get", "pods", "-o", "json").stdout)["items"]
    assert pods
    for pod in pods:
        spec = pod["spec"]
        assert spec["securityContext"]["runAsNonRoot"] is True, pod["metadata"]["name"]
        assert spec["securityContext"]["seccompProfile"]["type"] == "RuntimeDefault", pod["metadata"]["name"]
        assert spec.get("automountServiceAccountToken") is False, pod["metadata"]["name"]
        for c in spec["containers"] + spec.get("initContainers", []):
            sc = c["securityContext"]
            assert sc["allowPrivilegeEscalation"] is False and sc["capabilities"]["drop"] == ["ALL"], c[
                "name"
            ]
            assert c["resources"]["limits"] and c["resources"]["requests"], c["name"]


def test_the_api_autoscaler_reads_metrics() -> None:
    deadline = time.monotonic() + 120
    while True:
        hpa = json.loads(kubectl("get", "hpa", "api", "-o", "json").stdout)
        current = hpa.get("status", {}).get("currentMetrics") or []
        if current or time.monotonic() > deadline:
            break
        time.sleep(10)
    assert current and current[0]["resource"]["name"] == "cpu", hpa.get("status")
