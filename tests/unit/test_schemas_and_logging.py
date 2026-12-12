import json
import logging

import pytest
from pydantic import ValidationError

from promoops.audit import sanitize_arguments
from promoops.inventory.schemas import StockAvailabilityQuery
from promoops.log import JsonFormatter, redact


@pytest.mark.parametrize(
    "sku",
    [
        "wb-100-blue",  # lower case: no silent normalization
        "WB-100'; DROP TABLE products;--",
        "WB-100 OR 1=1",
        "../../etc/passwd",
        "WB_100",
        "A",
        "A" * 65,
        "",
    ],
)
def test_sku_rejected(sku: str) -> None:
    with pytest.raises(ValidationError):
        StockAvailabilityQuery(sku=sku, quantity=1)


@pytest.mark.parametrize("quantity", [0, -1, 1_000_001])
def test_quantity_bounds(quantity: int) -> None:
    with pytest.raises(ValidationError):
        StockAvailabilityQuery(sku="WB-100-BLUE", quantity=quantity)


def test_warehouse_filter_rules() -> None:
    assert StockAvailabilityQuery(sku="WB-100-BLUE", quantity=1, warehouse_codes=["ORL-01"]).warehouse_codes
    with pytest.raises(ValidationError, match="unique"):
        StockAvailabilityQuery(sku="WB-100-BLUE", quantity=1, warehouse_codes=["ORL-01", "ORL-01"])
    with pytest.raises(ValidationError):
        StockAvailabilityQuery(sku="WB-100-BLUE", quantity=1, warehouse_codes=["orl-01"])
    with pytest.raises(ValidationError):
        StockAvailabilityQuery(
            sku="WB-100-BLUE", quantity=1, warehouse_codes=[f"AA{chr(65 + i)}-01" for i in range(11)]
        )


def test_extra_fields_forbidden() -> None:
    with pytest.raises(ValidationError):
        StockAvailabilityQuery.model_validate({"sku": "WB-100-BLUE", "quantity": 1, "sql": "SELECT 1"})


def test_redact_removes_tokens_and_secrets() -> None:
    jwt_like = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJhYmMifQ.c2lnbmF0dXJl"
    text = f"Authorization: Bearer {jwt_like} client_secret=s3cr3t password=hunter2 raw={jwt_like}"
    out = redact(text)
    assert jwt_like not in out and "s3cr3t" not in out and "hunter2" not in out


def test_json_formatter_redacts_extra_fields() -> None:
    record = logging.LogRecord("t", logging.INFO, __file__, 1, "token=%s", ("abc.def",), None)
    record.authorization = "Bearer xyz"
    record.details = {"password": "p", "sku": "WB-100-BLUE"}
    payload = json.loads(JsonFormatter().format(record))
    assert payload["authorization"] == "[REDACTED]"
    assert payload["details"] == {"password": "[REDACTED]", "sku": "WB-100-BLUE"}
    assert "abc.def" not in payload["msg"]


def test_audit_argument_sanitization() -> None:
    out = sanitize_arguments({"sku": "X" * 500, "warehouse_codes": ["A"] * 50, "obj": {"nested": 1}})
    assert len(out["sku"]) == 128
    assert len(out["warehouse_codes"]) == 20
    assert isinstance(out["obj"], str)


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("connect failed postgresql+asyncpg://promoops:S3cretPw@postgres:5432/promoops", "S3cretPw"),
        ('payload {"password": "abc123", "sku": "X"}', "abc123"),
        ("Authorization: Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
        ("{'client_secret': 'zzz999'}", "zzz999"),
    ],
)
def test_redaction_gaps_from_security_review(text: str, secret: str) -> None:
    """Regression for security review L-3."""
    assert secret not in redact(text)


def test_list_extras_are_redacted() -> None:
    record = logging.LogRecord("t", logging.INFO, __file__, 1, "m", (), None)
    record.items = ["Bearer abc.def.ghi", "plain"]
    payload = json.loads(JsonFormatter().format(record))
    assert "abc.def.ghi" not in json.dumps(payload)


def test_xml_password_elements_are_redacted() -> None:
    envelope = "<ns0:id>u</ns0:id><ns0:password>S3cr3t!</ns0:password><password>p2</password>"
    out = redact(envelope)
    assert "S3cr3t!" not in out and "p2" not in out and "<ns0:id>u</ns0:id>" in out


def test_header_style_api_key_is_redacted() -> None:
    assert "sekret" not in redact("{'X-Api-Key': 'sekret', 'Accept': 'json'}")


def test_settings_reject_upstream_budget_exceeding_tool_timeout() -> None:
    """R2b-10: a retry budget longer than the tool deadline would hide upstream error codes."""
    from pydantic import ValidationError

    from tests.conftest import make_settings

    make_settings("postgresql+asyncpg://x/y")  # defaults are consistent
    with pytest.raises(ValidationError, match="carrier worst case"):
        make_settings("postgresql+asyncpg://x/y", carrier_timeout_seconds=10, carrier_max_retries=2)
    with pytest.raises(ValidationError, match="ERP worst case"):
        make_settings("postgresql+asyncpg://x/y", erp_timeout_seconds=10)
    with pytest.raises(ValidationError, match="catalog worst case"):
        make_settings("postgresql+asyncpg://x/y", catalog_timeout_seconds=10)


def test_business_holidays_parse_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import date

    from promoops.config import Settings

    monkeypatch.setenv("PROMOOPS_BUSINESS_HOLIDAYS", '["2026-12-25","2027-01-01"]')
    s = Settings(_env_file=None, database_url="postgresql+asyncpg://x/y", oidc_issuer="i", oidc_jwks_url="j")  # type: ignore[call-arg]
    assert s.business_holidays == [date(2026, 12, 25), date(2027, 1, 1)]


@pytest.mark.parametrize(
    "origin", ["*", "null", "http://localhost:5180/", "javascript:alert(1)", "localhost:5180"]
)
def test_dashboard_origins_must_be_exact(origin: str) -> None:
    from tests.conftest import make_settings

    with pytest.raises(ValueError, match="exact http"):
        make_settings("postgresql+asyncpg://u:p@db/x", dashboard_origins=[origin])
    assert make_settings("postgresql+asyncpg://u:p@db/x", dashboard_origins=["http://localhost:5180"])
