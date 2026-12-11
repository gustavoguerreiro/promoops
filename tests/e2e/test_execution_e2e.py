"""Spec 4c end-to-end: approved orders reach the real SOAP ERP through the agent, exactly once, including
the commit-then-hang path resolved by `make reconcile` (AC4c-01, AC4c-02, AC4c-06)."""

import asyncio
import json
import re
import subprocess

import asyncpg
import httpx
import pytest

from tests.e2e.test_approvals_e2e import API, _secret, approval_for, ask, draft_question, login, quote_for

pytestmark = pytest.mark.e2e


async def approved_for(customer: str) -> str:
    quote_id = await quote_for("rita.rep")
    drafted = await ask("rita.rep", draft_question(quote_id, customer))
    assert "is PENDING" in drafted["answer"], drafted["answer"]
    approval = await approval_for(quote_id)
    otto = await login("otto.ops", "orders:approve")
    async with httpx.AsyncClient(timeout=20) as http:
        ok = await http.post(f"{API}/approvals/{approval['id']}/approve",
                             json={"payload_digest": approval["payload_digest"]},
                             headers={"Authorization": f"Bearer {otto}"})  # fmt: skip
    assert ok.status_code == 200, ok.text
    return str(approval["id"])


def execute_question(approval_id: str) -> str:
    return f"Submit the approved purchase order for approval {approval_id}."


async def execution_row(approval_id: str) -> asyncpg.Record:
    conn = await asyncpg.connect(host="127.0.0.1", port=5433, user="promoops", database="promoops",
                                 password=_secret("POSTGRES_PASSWORD"))  # fmt: skip
    try:
        row = await conn.fetchrow("SELECT * FROM po_executions WHERE approval_id = $1::uuid", approval_id)
    finally:
        await conn.close()
    assert row is not None
    return row


async def test_approved_order_reaches_the_erp_once() -> None:
    """AC4c-01."""
    approval_id = await approved_for("C1001")
    first = await ask("rita.rep", execute_question(approval_id))
    match = re.search(r"ERP purchase order (PO-\d+)", first["answer"])
    assert first["status"] == "completed" and ": SUBMITTED." in first["answer"] and match, first["answer"]
    again = await ask("rita.rep", execute_question(approval_id))
    assert match.group(1) in again["answer"] and "attempts: 1" in again["answer"]  # replay, not a second send
    status = await ask("rita.rep", f"Why hasn't {match.group(1)} shipped?")
    assert status["status"] == "completed" and match.group(1) in status["answer"]


async def test_commit_then_hang_is_resolved_by_reconciliation() -> None:
    """AC4c-02."""
    approval_id = await approved_for("C1009")
    first = await ask("rita.rep", execute_question(approval_id))
    assert "EXECUTION_UNCERTAIN" in first["answer"] and "Do not submit it again" in first["answer"], first[
        "answer"
    ]
    again = await ask("rita.rep", execute_question(approval_id))
    assert "EXECUTION_UNCERTAIN" in again["answer"] and "attempts: 1" in again["answer"]
    done = await asyncio.to_thread(
        subprocess.run,
        ["docker", "compose", "run", "--rm", "--no-deps", "orders-mcp", "python", "-m", "promoops.ops.reconcile"],
        capture_output=True, text=True, timeout=120, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr[-2000:]
    report = json.loads(done.stdout.strip().splitlines()[-1])["reconciliation"]
    assert report["submitted"] >= 1
    row = await execution_row(approval_id)
    assert row["status"] == "SUBMITTED" and row["erp_purchase_order_number"] and row["attempts"] == 1
    assert row["last_error_code"] == "RECONCILED"
    # The audit row of the uncertain call records the business state, not a bare "success" (R4c-06).
    conn = await asyncpg.connect(host="127.0.0.1", port=5433, user="promoops", database="promoops",
                                 password=_secret("POSTGRES_PASSWORD"))  # fmt: skip
    try:
        codes = {r["error_code"] for r in await conn.fetch(
            "SELECT error_code FROM tool_invocations WHERE tool_name = 'submit_approved_purchase_order' "
            "AND arguments->>'approval_id' = $1", approval_id)}  # fmt: skip
    finally:
        await conn.close()
    assert "EXECUTION_UNCERTAIN" in codes


async def test_credit_hold_is_rejected_and_others_cannot_execute() -> None:
    """AC4c-06 and the in-band rejection path."""
    approval_id = await approved_for("C1008")
    sam = await ask("sam.support", execute_question(approval_id))
    assert "FORBIDDEN" in sam["answer"], sam["answer"]  # sam's delegated token has no orders:execute
    rejected = await ask("rita.rep", execute_question(approval_id))
    assert ": REJECTED." in rejected["answer"], rejected["answer"]
    assert (await execution_row(approval_id))["last_error_code"] == "ERP_REJECTED_210"
