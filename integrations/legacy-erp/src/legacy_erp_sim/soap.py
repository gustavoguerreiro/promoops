"""SOAP 1.1 envelope handling for the simulated ERP: hardened parsing, XSD validation, fault building.

Security posture (spec 2a §10): requests are untrusted XML. We refuse any DTD before and after parsing,
never resolve entities, never touch the network, cap the body size, and validate the operation payload
against the contract XSD before any business logic runs.
"""

import copy
import re
from pathlib import Path

from lxml import etree

SOAP_ENV = "http://schemas.xmlsoap.org/soap/envelope/"
NS = "urn:promoops:legacy-erp:orders:v1"
XSD_NS = "http://www.w3.org/2001/XMLSchema"
MAX_REQUEST_BYTES = 256 * 1024

_DTD_MARKER = re.compile(rb"<!\s*(DOCTYPE|ENTITY)", re.IGNORECASE)


class SoapFaultError(Exception):
    """A protocol-level problem reported as a SOAP Fault (HTTP 500)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code  # "Client" or "Server"
        self.message = message


def secure_parser() -> etree.XMLParser:
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
        remove_comments=True,
        remove_pis=True,
    )


def load_contract_schema(wsdl_path: Path) -> etree.XMLSchema:
    wsdl = etree.parse(str(wsdl_path), secure_parser())
    schema_el = wsdl.find(f".//{{{XSD_NS}}}schema")
    if schema_el is None:
        raise RuntimeError("WSDL has no inline xsd:schema")
    return etree.XMLSchema(schema_el)


def parse_request(raw: bytes, schema: etree.XMLSchema) -> etree._Element:
    """Return the validated operation element (first child of soap:Body)."""
    if len(raw) > MAX_REQUEST_BYTES:
        raise SoapFaultError("Client", "Request too large.")
    # Defence in depth: refuse DTDs textually *and* structurally.
    if _DTD_MARKER.search(raw):
        raise SoapFaultError("Client", "DTDs are not allowed.")
    try:
        root = etree.fromstring(raw, secure_parser())
    except etree.XMLSyntaxError:
        raise SoapFaultError("Client", "Malformed XML.") from None
    if root.getroottree().docinfo.internalDTD is not None:
        raise SoapFaultError("Client", "DTDs are not allowed.")
    if root.tag != f"{{{SOAP_ENV}}}Envelope":
        raise SoapFaultError("Client", "Not a SOAP 1.1 envelope.")
    body = root.find(f"{{{SOAP_ENV}}}Body")
    if body is None or len(body) != 1:
        raise SoapFaultError("Client", "SOAP Body must contain exactly one element.")
    operation = body[0]
    # Validate the payload as its own document against the contract schema.
    if not schema.validate(etree.ElementTree(copy.deepcopy(operation))):
        first = schema.error_log.last_error
        detail = first.message if first is not None else "schema violation"
        raise SoapFaultError("Client", f"Request does not match the contract: {detail[:200]}")
    return operation


def text(element: etree._Element, name: str) -> str:
    value = element.findtext(f"{{{NS}}}{name}")
    if value is None:
        raise SoapFaultError("Client", f"Missing element {name}.")
    return str(value).strip()


def envelope(payload: etree._Element) -> bytes:
    env = etree.Element(f"{{{SOAP_ENV}}}Envelope", nsmap={"soap": SOAP_ENV})
    body = etree.SubElement(env, f"{{{SOAP_ENV}}}Body")
    body.append(payload)
    return bytes(etree.tostring(env, xml_declaration=True, encoding="utf-8"))


def fault(code: str, message: str) -> bytes:
    env = etree.Element(f"{{{SOAP_ENV}}}Envelope", nsmap={"soap": SOAP_ENV})
    body = etree.SubElement(env, f"{{{SOAP_ENV}}}Body")
    flt = etree.SubElement(body, f"{{{SOAP_ENV}}}Fault")
    # SOAP 1.1 fault children are unqualified.
    etree.SubElement(flt, "faultcode").text = f"soap:{code}"
    etree.SubElement(flt, "faultstring").text = message
    return bytes(etree.tostring(env, xml_declaration=True, encoding="utf-8"))


def el(tag: str, value: object | None = None, *, nil: bool = False) -> etree._Element:
    element = etree.Element(f"{{{NS}}}{tag}", nsmap={None: NS})
    if nil:
        element.set("{http://www.w3.org/2001/XMLSchema-instance}nil", "true")
    elif value is not None:
        element.text = str(value)
    return element


def child(
    parent: etree._Element, tag: str, value: object | None = None, *, nil: bool = False
) -> etree._Element:
    node = el(tag, value, nil=nil)
    parent.append(node)
    return node
