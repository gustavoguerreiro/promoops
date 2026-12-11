"""Spec 4b end-to-end: real users, delegated agent runs that draft through orders-mcp, and human approval
through the API (AC4b-01, AC4b-03, AC4b-06)."""

import os
import re
from typing import Any

import asyncpg
import httpx
import jwt
import pytest

pytestmark = pytest.mark.e2e

TOKEN_URL = "http://localhost:8180/realms/promoops/protocol/openid-connect/token"
API = "http://localhost:8000/api/v1"
PRIMARY = "I need 2,000 customized blue water bottles delivered to Miami within 10 business days. Can we fulfill this order?"


def _secret(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        pytest.skip(f"{name} not set: run via `make test-e2e` with the stack up")
    return value


def _claims(token: str) -> dict[str, Any]:
    return jwt.decode(token, options={"verify_signature": False})  # inspection only


async def login(username: str, scope: str) -> str:
    async with httpx.AsyncClient(timeout=10) as http:
        resp = await http.post(TOKEN_URL, data={"grant_type": "password", "username": username, "scope": scope,
                                                "password": _secret("DEMO_USERS_PASSWORD")},
                               auth=("promoops-e2e-login", _secret("E2E_LOGIN_CLIENT_SECRET")))  # fmt: skip
    assert resp.status_code == 200, resp.text
    return str(resp.json()["access_token"])


async def ask(username: str, question: str) -> dict[str, Any]:
    token = await login(username, "agent:run")
    async with httpx.AsyncClient(timeout=150) as http:
        resp = await http.post(f"{API}/agent/runs", json={"question": question},
                               headers={"Authorization": f"Bearer {token}"})  # fmt: skip
    assert resp.status_code == 200, resp.text
    return dict(resp.json())


async def quote_for(username: str) -> str:
    body = await ask(username, PRIMARY)
    assert body["quotes"] and body["quotes"][0]["verdict"] == "FEASIBLE", body["answer"]
    return str(body["quotes"][0]["quote_id"])


def draft_question(quote_id: str, customer: str) -> str:
    return f"Draft a purchase order from quote {quote_id} for customer {customer}."


async def approval_for(quote_id: str) -> asyncpg.Record:
    conn = await asyncpg.connect(host="127.0.0.1", port=5433, user="promoops", database="promoops",
                                 password=_secret("POSTGRES_PASSWORD"))  # fmt: skip
    try:
        row = await conn.fetchrow(
            "SELECT a.id, a.payload_digest, a.status, a.requester, d.client_reference FROM approval_requests a "
            "JOIN purchase_order_drafts d ON d.id = a.draft_id WHERE d.quote_id = $1::uuid", quote_id)  # fmt: skip
    finally:
        await conn.close()
    assert row is not None
    return row


async def test_draft_request_and_human_approval() -> None:
    """AC4b-01: Rita quotes, drafts and requests approval through the agent; Olivia approves via the API."""
    quote_id = await quote_for("rita.rep")
    drafted = await ask("rita.rep", draft_question(quote_id, "C1001"))
    assert drafted["status"] == "completed" and "is PENDING" in drafted["answer"], drafted["answer"]
    assert "I cannot approve it" in drafted["answer"]
    approval = await approval_for(quote_id)
    assert approval["payload_digest"] in drafted["answer"]
    assert re.fullmatch(r"PRO-[A-Z2-7]{10}", approval["client_reference"])

    olivia = await login("olivia.ops", "orders:approve")
    headers = {"Authorization": f"Bearer {olivia}"}
    async with httpx.AsyncClient(timeout=20) as http:
        listed = await http.get(f"{API}/approvals", headers=headers)
        assert listed.status_code == 200 and str(approval["id"]) in {a["approval_id"] for a in listed.json()}
        detail = (await http.get(f"{API}/approvals/{approval['id']}", headers=headers)).json()
        assert (
            detail["payload"]["customer_number"] == "C1001" and detail["requester"] == approval["requester"]
        )
        ok = await http.post(f"{API}/approvals/{approval['id']}/approve",
                             json={"payload_digest": detail["payload_digest"]}, headers=headers)  # fmt: skip
        assert ok.status_code == 200 and ok.json()["status"] == "APPROVED"
        assert ok.json()["decided_by"] == f"user:{_claims(olivia)['sub']}"
        again = await http.post(f"{API}/approvals/{approval['id']}/approve",
                                json={"payload_digest": detail["payload_digest"]}, headers=headers)  # fmt: skip
        assert (again.status_code, again.json()["title"]) == (409, "APPROVAL_NOT_PENDING")


async def test_self_approval_refused() -> None:
    quote_id = await quote_for("olivia.ops")
    drafted = await ask("olivia.ops", draft_question(quote_id, "C1003"))
    assert "is PENDING" in drafted["answer"], drafted["answer"]
    approval = await approval_for(quote_id)
    olivia = await login("olivia.ops", "orders:approve")
    async with httpx.AsyncClient(timeout=20) as http:
        resp = await http.post(f"{API}/approvals/{approval['id']}/approve",
                               json={"payload_digest": approval["payload_digest"]},
                               headers={"Authorization": f"Bearer {olivia}"})  # fmt: skip
    assert (resp.status_code, resp.json()["title"]) == (403, "SELF_APPROVAL_FORBIDDEN")
    # A second manager can decide it (review R4b-10).
    otto = await login("otto.ops", "orders:approve")
    async with httpx.AsyncClient(timeout=20) as http:
        ok = await http.post(f"{API}/approvals/{approval['id']}/approve",
                             json={"payload_digest": approval["payload_digest"]},
                             headers={"Authorization": f"Bearer {otto}"})  # fmt: skip
    assert ok.status_code == 200 and ok.json()["integrity_verified"] is True


async def test_ownership_assignment_and_role_limits() -> None:
    """AC4b-03."""
    olivias_quote = await quote_for("olivia.ops")
    ritas_quote = await quote_for("rita.rep")
    other = await ask("rita.rep", draft_question(olivias_quote, "C1001"))
    assert "QUOTE_NOT_FOUND" in other["answer"], other["answer"]
    unassigned = await ask("rita.rep", draft_question(ritas_quote, "C1003"))
    assert "CUSTOMER_NOT_ASSIGNED" in unassigned["answer"], unassigned["answer"]
    support = await ask("sam.support", draft_question(ritas_quote, "C1001"))
    assert "FORBIDDEN" in support["answer"], support["answer"]  # sam's delegated token has no orders:draft


async def test_nobody_but_a_manager_can_hold_orders_approve() -> None:
    """AC4b-06."""
    rita = await login("rita.rep", "agent:run orders:approve")
    assert "orders:approve" not in _claims(rita).get("scope", "").split()
    async with httpx.AsyncClient(timeout=10) as http:
        svc = await http.post(TOKEN_URL, data={"grant_type": "client_credentials", "scope": "orders:approve"},
                              auth=("promoops-agent", _secret("AGENT_CLIENT_SECRET")))  # fmt: skip
        assert svc.status_code == 400 or "orders:approve" not in _claims(svc.json()["access_token"]).get(
            "scope", ""
        )
        olivia = await login("olivia.ops", "agent:run")
        exchanged = await http.post(TOKEN_URL, data={
            "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange", "subject_token": olivia,
            "subject_token_type": "urn:ietf:params:oauth:token-type:access_token", "scope": "orders:approve",
        }, auth=("promoops-agent", _secret("AGENT_CLIENT_SECRET")))  # fmt: skip
        assert (
            exchanged.status_code == 400 or "orders:approve" not in exchanged.json().get("scope", "").split()
        )
