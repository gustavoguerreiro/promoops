"""Spec 4c: the zeep adapter against the real SOAP simulator: submission, idempotency by client reference,
in-band rejection, commit-then-hang uncertainty and the reconciliation lookup (FR-4c-1, FR-4c-4)."""

import base64
import secrets
from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal

import pytest
from pydantic import SecretStr

from promoops.integrations.legacy_erp import ErpSubmitLine, ErpSubmitOrder, LegacyErpClient
from promoops.integrations.resilience import RetryPolicy
from tests.conftest import ERP_TEST_PASSWORD, ERP_TEST_USER, ERP_WSDL

pytestmark = pytest.mark.docker


@pytest.fixture
async def erp(erp_url: str) -> AsyncIterator[LegacyErpClient]:
    async def no_sleep(_: float) -> None:
        return None

    client = LegacyErpClient(wsdl_path=ERP_WSDL, endpoint_url=erp_url, username=ERP_TEST_USER,
                             password=SecretStr(ERP_TEST_PASSWORD), timeout_seconds=1.0,
                             retry=RetryPolicy(max_retries=0), sleep=no_sleep)  # fmt: skip
    yield client
    await client.aclose()


def reference() -> str:
    return "PRO-" + base64.b32encode(secrets.token_bytes(10)).decode()[:10]


def order(customer: str = "C1001", total: str = "1060.00", ref: str | None = None) -> ErpSubmitOrder:
    lines = (ErpSubmitLine("WB-100-BLUE", "WB-100-BLUE decorated", 200, Decimal("970.00")),
             ErpSubmitLine("SETUP-SP", "setup", 1, Decimal("50.00")),
             ErpSubmitLine("FRT-ORL-01", "freight GROUND 9 ctn", 1, Decimal("40.00")))  # fmt: skip
    return ErpSubmitOrder(ref or reference(), customer, "USD", date(2027, 1, 15), lines, Decimal(total))


async def test_submit_is_idempotent_by_client_reference(erp: LegacyErpClient) -> None:
    o = order()
    first = await erp.submit_purchase_order(o)
    assert first.outcome == "ACCEPTED" and first.purchase_order_number and first.order_total == o.order_total
    again = await erp.submit_purchase_order(o)
    assert again.outcome == "DUPLICATE" and again.purchase_order_number == first.purchase_order_number
    found = await erp.find_order_by_client_reference(o.client_reference)
    assert found is not None and found.purchase_order_number == first.purchase_order_number
    # The order is visible through the normal read path, with its lines.
    po = await erp.get_purchase_order(first.purchase_order_number)
    # Charges as single units keep the ERP's 4-decimal unit prices exact: the lines reproduce the total.
    assert sum(line.unit_price * line.quantity_ordered for line in po.lines) == o.order_total
    conflict = await erp.submit_purchase_order(order(ref=o.client_reference, total="1060.00").__class__(
        o.client_reference, "C1001", "USD", date(2027, 1, 15), o.lines[:2], Decimal("1020.00")))  # fmt: skip
    # An order exists under this reference: never reported as "not created" (review R4c-02).
    assert (conflict.outcome, conflict.error_code) == ("CONFLICT", "ERP_REFERENCE_CONFLICT")


async def test_rejections_and_unknown_reference(erp: LegacyErpClient) -> None:
    credit_hold = await erp.submit_purchase_order(order("C1008"))
    assert (credit_hold.outcome, credit_hold.error_code) == ("REJECTED", "ERP_REJECTED_210")
    mismatch = await erp.submit_purchase_order(order(total="1.00"))
    assert (mismatch.outcome, mismatch.error_code) == ("REJECTED", "ERP_REJECTED_220")
    assert await erp.find_order_by_client_reference(reference()) is None


async def test_commit_then_hang_is_uncertain_and_found_by_reconciliation(erp: LegacyErpClient) -> None:
    o = order("C1009")
    result = await erp.submit_purchase_order(o)
    assert (result.outcome, result.error_code) == ("UNCERTAIN", "ERP_TIMEOUT")
    found = await erp.find_order_by_client_reference(o.client_reference)
    assert found is not None and found.order_total == o.order_total  # it was committed after all


async def test_connection_refused_is_not_sent() -> None:
    from tests.conftest import free_port

    # 5 s: Windows reports a refused loopback connection only after ~2 s (review R4c-08).
    client = LegacyErpClient(wsdl_path=ERP_WSDL, endpoint_url=f"http://127.0.0.1:{free_port()}/erp/OrderService",
                             username=ERP_TEST_USER, password=SecretStr(ERP_TEST_PASSWORD), timeout_seconds=5.0)  # fmt: skip
    try:
        result = await client.submit_purchase_order(order())
    finally:
        await client.aclose()
    assert (result.outcome, result.error_code) == ("NOT_SENT", "ERP_UNAVAILABLE")


async def test_parallel_submissions_of_one_reference_create_one_order(erp: LegacyErpClient) -> None:
    """AC4c-02's ERP side: whatever races, the ERP holds exactly one order per client reference."""
    import asyncio

    o = order()
    results = await asyncio.gather(*(erp.submit_purchase_order(o) for _ in range(6)))
    assert sorted(r.outcome for r in results) == ["ACCEPTED"] + ["DUPLICATE"] * 5
    assert len({r.purchase_order_number for r in results}) == 1


async def test_bad_credentials_mean_not_sent(erp_url: str) -> None:
    """Review R4c-02: an authentication failure created nothing and must stay retryable."""
    client = LegacyErpClient(wsdl_path=ERP_WSDL, endpoint_url=erp_url, username=ERP_TEST_USER,
                             password=SecretStr("wrong-password"), timeout_seconds=2.0)  # fmt: skip
    try:
        result = await client.submit_purchase_order(order())
    finally:
        await client.aclose()
    assert (result.outcome, result.error_code) == ("NOT_SENT", "ERP_AUTH_FAILED")
