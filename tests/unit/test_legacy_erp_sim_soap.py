"""Hardening of the simulator's SOAP parser (spec 2a §10): it is the server-side XML attack surface."""

import pytest
from legacy_erp_sim import soap

from tests.conftest import ERP_WSDL

SCHEMA = soap.load_contract_schema(ERP_WSDL)

ENV = '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>{}</soap:Body></soap:Envelope>'
VALID_OP = (
    '<GetOrderStatusRequest xmlns="urn:promoops:legacy-erp:orders:v1"><wsVersion>1.0.0</wsVersion><id>u</id>'
    "<password>p</password><queryType>1</queryType><referenceNumber>10245</referenceNumber></GetOrderStatusRequest>"
)


def fault_of(raw: bytes) -> soap.SoapFaultError:
    with pytest.raises(soap.SoapFaultError) as exc_info:
        soap.parse_request(raw, SCHEMA)
    return exc_info.value


def test_valid_request_parses() -> None:
    op = soap.parse_request(ENV.format(VALID_OP).encode(), SCHEMA)
    assert soap.text(op, "referenceNumber") == "10245"


@pytest.mark.parametrize(
    "payload",
    [
        # Classic XXE file read
        b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
        + ENV.format(VALID_OP).encode(),
        # Billion laughs (entity expansion bomb)
        b'<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]>'
        + ENV.format(VALID_OP).encode(),
        # Lower-case / spaced variants
        b"<!doctype r>" + ENV.format(VALID_OP).encode(),
        b"<! DOCTYPE r>" + ENV.format(VALID_OP).encode(),
    ],
)
def test_dtds_and_entities_rejected(payload: bytes) -> None:
    fault = fault_of(payload)
    assert fault.code == "Client" and "DTD" in fault.message


@pytest.mark.parametrize(
    ("payload", "fragment"),
    [
        (b"<soap:Envelope><unclosed", "Malformed"),
        (b"<NotSoap/>", "envelope"),
        (ENV.format(VALID_OP + VALID_OP).encode(), "exactly one"),
        (ENV.format(VALID_OP.replace("10245", "10245' OR 1=1")).encode(), "contract"),
        (
            ENV.format(VALID_OP.replace("<queryType>1</queryType>", "<queryType>7</queryType>")).encode(),
            "contract",
        ),
        (ENV.format("<Unknown xmlns='urn:promoops:legacy-erp:orders:v1'/>").encode(), "contract"),
        (b" " * (soap.MAX_REQUEST_BYTES + 1), "too large"),
    ],
)
def test_protocol_violations_are_client_faults(payload: bytes, fragment: str) -> None:
    fault = fault_of(payload)
    assert fault.code == "Client" and fragment.lower() in fault.message.lower()


def test_fault_document_is_soap11() -> None:
    body = soap.fault("Server", "boom").decode()
    assert "<faultcode>soap:Server</faultcode>" in body and "<faultstring>boom</faultstring>" in body


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le"])
def test_dtd_in_utf16_is_rejected_structurally(encoding: str) -> None:
    """The textual pre-check cannot see a UTF-16 DOCTYPE; the post-parse internalDTD check must (R2a-12)."""
    doc = '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE r [<!ENTITY x "y">]>' + ENV.format(VALID_OP)
    raw = doc.encode(encoding)
    assert b"<!DOCTYPE" not in raw  # the regex really cannot see it
    fault = fault_of(raw)
    assert fault.code == "Client"
