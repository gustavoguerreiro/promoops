"""The dashboard container (spec 6a, FR-6a-6 / AC6a-04): hardened runtime and security headers."""

import json
import subprocess

import httpx
import pytest

pytestmark = pytest.mark.e2e

WEB = "http://localhost:5180"


def _run(*cmd: str) -> str:
    """Docker CLI calls with fixed arguments (no user input reaches them)."""
    out = subprocess.run(cmd, capture_output=True, encoding="utf-8", timeout=60, check=True)  # noqa: S603
    return out.stdout.strip()


def _compose(*args: str) -> str:
    return _run("docker", "compose", *args)


def test_shell_has_strict_csp_and_security_headers() -> None:
    resp = httpx.get(f"{WEB}/orders")  # a client-side route: served the app shell
    assert resp.status_code == 200 and '<div id="root">' in resp.text
    csp = resp.headers["content-security-policy"]
    for directive in (
        "default-src 'self'",
        "script-src 'self'",
        "frame-ancestors 'none'",
        "object-src 'none'",
        "connect-src 'self' http://localhost:8000 http://localhost:8180",
    ):
        assert directive in csp
    assert "unsafe-eval" not in csp and "script-src 'self' 'unsafe-inline'" not in csp
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["referrer-policy"] == "no-referrer"
    assert resp.headers["cache-control"] == "no-store"
    assert "server" not in resp.headers or "nginx/" not in resp.headers["server"]  # no version banner


def test_assets_are_immutable_and_hashed() -> None:
    html = httpx.get(WEB).text
    asset = html.split('src="')[1].split('"')[0]
    assert asset.startswith("/assets/")
    resp = httpx.get(f"{WEB}{asset}")
    assert resp.status_code == 200 and "immutable" in resp.headers["cache-control"]


def test_container_runs_unprivileged_and_read_only() -> None:
    assert _compose("exec", "-T", "web", "id", "-u") != "0"
    container = _compose("ps", "-q", "web")
    host = json.loads(_run("docker", "inspect", container))[0]["HostConfig"]
    assert host["ReadonlyRootfs"] is True
    assert host["CapDrop"] == ["ALL"]
    assert "no-new-privileges:true" in host["SecurityOpt"]
