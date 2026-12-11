"""Spec 4a end-to-end: real Keycloak users, role-gated scopes, RFC 8693 exchange, the API container acting
for the caller (AC4a-01..05). Users log in through the TEST-ONLY password-grant client."""

import os
from typing import Any

import asyncpg
import httpx
import jwt
import pytest

pytestmark = pytest.mark.e2e

TOKEN_URL = "http://localhost:8180/realms/promoops/protocol/openid-connect/token"
API = "http://localhost:8000/api/v1/agent/runs"
PRIMARY = "I need 2,000 customized blue water bottles delivered to Miami within 10 business days. Can we fulfill this order?"
READ_SCOPES = ("inventory:read", "orders:read", "logistics:read", "catalog:read")
EXPECTED = {  # spec 4a §6
    "rita.rep": {"inventory:read", "orders:read", "logistics:read", "catalog:read", "agent:run"},
    "sam.support": {"inventory:read", "orders:read", "logistics:read", "catalog:read", "agent:run"},
    "will.warehouse": {"inventory:read", "logistics:read", "agent:run"},
    "olivia.ops": {"inventory:read", "orders:read", "logistics:read", "catalog:read", "agent:run"},
    "otto.ops": {"inventory:read", "orders:read", "logistics:read", "catalog:read", "agent:run"},
    "andy.auditor": set(),
}


def _secret(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        pytest.skip(f"{name} not set: run via `make test-e2e` with the stack up")
    return value


def _claims(token: str) -> dict[str, Any]:
    return jwt.decode(token, options={"verify_signature": False})  # inspection only; servers verify


async def login(username: str, scope: str = "agent:run") -> str:
    async with httpx.AsyncClient(timeout=10) as http:
        resp = await http.post(TOKEN_URL, data={"grant_type": "password", "username": username,
                                                "password": _secret("DEMO_USERS_PASSWORD"), "scope": scope},
                               auth=("promoops-e2e-login", _secret("E2E_LOGIN_CLIENT_SECRET")))  # fmt: skip
    assert resp.status_code == 200, resp.text
    return str(resp.json()["access_token"])


async def exchange(subject: str, scope: str) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=10) as http:
        resp = await http.post(TOKEN_URL, data={
            "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange", "subject_token": subject,
            "subject_token_type": "urn:ietf:params:oauth:token-type:access_token", "scope": scope,
        }, auth=("promoops-agent", _secret("AGENT_CLIENT_SECRET")))  # fmt: skip
    assert resp.status_code == 200, resp.text
    return dict(resp.json())


async def _db() -> asyncpg.Connection:
    return await asyncpg.connect(host="127.0.0.1", port=5433, user="promoops", database="promoops",
                                 password=_secret("POSTGRES_PASSWORD"))  # fmt: skip


@pytest.mark.parametrize("username", sorted(EXPECTED))
async def test_role_gated_scopes_for_each_user(username: str) -> None:
    """AC4a-01: login and exchange grant exactly what the user's role allows."""
    user = await login(username, scope="agent:run")
    granted_login = set(_claims(user).get("scope", "").split()) & {"agent:run"}
    assert granted_login == EXPECTED[username] & {"agent:run"}
    delegated = set()
    for scope in READ_SCOPES:
        body = await exchange(user, scope)
        claims = _claims(body["access_token"])
        if scope in body.get("scope", "").split():
            delegated.add(scope)
            assert claims["sub"] == _claims(user)["sub"] and claims["azp"] == "promoops-agent"
            assert claims["aud"] in ("http://localhost:8101/mcp", "http://localhost:8102/mcp",
                                     "http://localhost:8103/mcp", "http://localhost:8104/mcp")  # fmt: skip
        else:
            assert "aud" not in claims or not claims["aud"]  # no scope -> no MCP audience
    assert delegated == EXPECTED[username] - {"agent:run"}


async def test_rita_delegated_run_is_attributed_to_rita() -> None:
    """AC4a-02."""
    token = await login("rita.rep")
    rita = _claims(token)["sub"]
    async with httpx.AsyncClient(timeout=150) as http:
        resp = await http.post(API, json={"question": PRIMARY}, headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "completed" and body["quotes"][0]["verdict"] == "FEASIBLE"
    assert body["unavailable_servers"] == {}
    conn = await _db()
    try:
        owner = await conn.fetchval("SELECT requested_by FROM agent_runs WHERE id = $1::uuid", body["run_id"])
        audit = await conn.fetch("SELECT DISTINCT subject, client_id FROM tool_invocations WHERE correlation_id = $1",
                                 body["run_id"])  # fmt: skip
    finally:
        await conn.close()
    assert owner == f"user:{rita}"
    # Every MCP server saw the user as subject and the agent as the acting client.
    assert [(r["subject"], r["client_id"]) for r in audit] == [(rita, "promoops-agent")]


async def test_warehouse_operator_cannot_reach_orders_or_catalog_through_the_agent() -> None:
    """AC4a-03: the agent cannot exceed the user."""
    token = await login("will.warehouse")
    async with httpx.AsyncClient(timeout=150) as http:
        resp = await http.post(API, json={"question": PRIMARY}, headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["unavailable_servers"] == {
        "catalog": "NOT_PERMITTED_FOR_USER",
        "orders": "NOT_PERMITTED_FOR_USER",
    }
    assert body["quotes"] == []


async def test_api_rejections_and_run_ownership() -> None:
    """AC4a-04."""
    async with httpx.AsyncClient(timeout=150) as http:
        assert (await http.post(API, json={"question": "q"})).status_code == 401
        # A service account cannot obtain agent:run (role-gated): Keycloak refuses the request, or omits the
        # scope; either way no token for the API exists.
        svc = await http.post(TOKEN_URL, data={"grant_type": "client_credentials", "scope": "agent:run"},
                              auth=("promoops-agent", _secret("AGENT_CLIENT_SECRET")))  # fmt: skip
        if svc.status_code == 200:
            svc_token = svc.json()["access_token"]
            assert "agent:run" not in _claims(svc_token).get("scope", "").split()
            denied = await http.post(
                API, json={"question": "q"}, headers={"Authorization": f"Bearer {svc_token}"}
            )
            assert denied.status_code == 401
        else:
            assert svc.status_code == 400 and svc.json()["error"] == "invalid_scope"
        # The auditor logs in but holds no agent:run: the token is not for the API.
        auditor = await login("andy.auditor")
        # Without agent:run the token has no promoops-api audience at all, so it is not even for the API.
        assert "aud" not in _claims(auditor) or "promoops-api" not in str(_claims(auditor)["aud"])
        assert (await http.post(API, json={"question": "q"},
                                headers={"Authorization": f"Bearer {auditor}"})).status_code == 401  # fmt: skip

        sam = await login("sam.support")
        run = await http.post(API, json={"question": "Why hasn't PO-10245 shipped?"},
                              headers={"Authorization": f"Bearer {sam}"})  # fmt: skip
        assert run.status_code == 200 and run.json()["status"] == "completed"
        run_id = run.json()["run_id"]
        own = await http.get(f"{API}/{run_id}", headers={"Authorization": f"Bearer {sam}"})
        assert own.status_code == 200 and own.json()["steps"]
        rita = await login("rita.rep")
        other = await http.get(f"{API}/{run_id}", headers={"Authorization": f"Bearer {rita}"})
        assert other.status_code == 404


@pytest.mark.parametrize("extra", [
    {"audience": "promoops-api"},
    {"audience": "promoops-web"},
    {"requested_subject": "olivia.ops"},
])  # fmt: skip
async def test_exchange_refuses_audience_and_impersonation_parameters(extra: dict[str, str]) -> None:
    """Review R4a-09: the agent cannot retarget a token at the API or impersonate another user."""
    subject = await login("rita.rep")
    async with httpx.AsyncClient(timeout=10) as http:
        resp = await http.post(TOKEN_URL, data={
            "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange", "subject_token": subject,
            "subject_token_type": "urn:ietf:params:oauth:token-type:access_token", "scope": "orders:read", **extra,
        }, auth=("promoops-agent", _secret("AGENT_CLIENT_SECRET")))  # fmt: skip
    assert resp.status_code in (400, 403), resp.text


async def test_exchange_refuses_service_account_and_garbage_subjects() -> None:
    async with httpx.AsyncClient(timeout=10) as http:
        svc = (await http.post(TOKEN_URL, data={"grant_type": "client_credentials", "scope": "inventory:read"},
                               auth=("promoops-demo-agent", _secret("DEMO_AGENT_CLIENT_SECRET")))).json()["access_token"]  # fmt: skip
        for subject in (svc, "not-a-token"):
            resp = await http.post(TOKEN_URL, data={
                "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange", "subject_token": subject,
                "subject_token_type": "urn:ietf:params:oauth:token-type:access_token", "scope": "orders:read",
            }, auth=("promoops-agent", _secret("AGENT_CLIENT_SECRET")))  # fmt: skip
            assert resp.status_code in (400, 403), resp.text


async def test_exchanged_tokens_get_a_fresh_lifespan() -> None:
    """Review R4a-01 pins Keycloak 26.4's real behaviour: an exchanged token is NOT capped by the subject
    token's expiry; it gets the realm lifespan (300 s), bounded by the user's SSO session. Spec 4a and
    KNOWN_LIMITATIONS describe the consequence (a delegated token may outlive the user's access token)."""
    subject = await login("rita.rep")
    body = await exchange(subject, "inventory:read")
    delegated = _claims(body["access_token"])
    assert body["expires_in"] == 300
    assert delegated["exp"] >= _claims(subject)["exp"]
