"""Simulated legacy ERP: SOAP order service over a legacy Postgres schema.

Fault injection (simulation only, documented in specs/features/2a-legacy-erp-orders.md §9) is keyed on
reserved order numbers 99901-99906 so tests and demos are deterministic.
"""

import asyncio
import hmac
import itertools
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import asyncpg
from lxml import etree
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.routing import Route

from legacy_erp_sim import soap

logger = logging.getLogger("legacy_erp_sim")

TERMINAL_STATUSES = (80, 99)
ERP_TZ = ZoneInfo("America/New_York")  # the ERP keeps local wall-clock time
NO_DATE = "00000000"
SOAP_PATH = "/erp/OrderService"


@dataclass(frozen=True)
class SimConfig:
    database_dsn: str
    username: str
    password: str
    wsdl_path: Path
    schema_sql_path: Path


def legacy_date(value: str) -> str | None:
    """CHAR(8) 'YYYYMMDD' -> 'YYYY-MM-DD'; '00000000' or blanks -> None."""
    value = value.strip()
    if not value or value == NO_DATE:
        return None
    return f"{value[0:4]}-{value[4:6]}-{value[6:8]}"


def legacy_timestamp(value: str) -> str:
    """CHAR(14) local 'YYYYMMDDHHMMSS' -> xsd:dateTime *without* zone (legacy behaviour kept on purpose)."""
    v = value.strip()
    return f"{v[0:4]}-{v[4:6]}-{v[6:8]}T{v[8:10]}:{v[10:12]}:{v[12:14]}"


async def _bounded_body(request: Request) -> bytes:
    """Refuse oversized requests before buffering them (review R2a-07)."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > soap.MAX_REQUEST_BYTES:
        raise soap.SoapFaultError("Client", "Request too large.")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > soap.MAX_REQUEST_BYTES:
            raise soap.SoapFaultError("Client", "Request too large.")
    return bytes(body)


def create_app(config: SimConfig) -> Starlette:
    schema = soap.load_contract_schema(config.wsdl_path)
    wsdl_bytes = config.wsdl_path.read_bytes()
    state: dict[str, asyncpg.Pool] = {}
    flaky_counter = itertools.count()

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        pool = await asyncpg.create_pool(config.database_dsn, min_size=1, max_size=5, command_timeout=5)
        async with pool.acquire() as conn:
            await conn.execute(config.schema_sql_path.read_text(encoding="utf-8"))
        state["pool"] = pool
        try:
            yield
        finally:
            await pool.close()

    def authenticated(op: etree._Element) -> bool:
        # Compare bytes: compare_digest raises TypeError on non-ASCII str (review R2a-06).
        ok_user = hmac.compare_digest(soap.text(op, "id").encode(), config.username.encode())
        ok_pass = hmac.compare_digest(soap.text(op, "password").encode(), config.password.encode())
        return ok_user and ok_pass

    def error_payload(response_tag: str, code: int, description: str) -> etree._Element:
        payload = soap.el(response_tag)
        err = soap.child(payload, "ErrorMessage")
        soap.child(err, "code", code)
        soap.child(err, "description", description)
        return payload

    async def injected_fault(number: str) -> Response | None:
        """Deterministic failure modes for integration tests (never present in a real system)."""
        if number == "99901":
            await asyncio.sleep(8)
            return None
        if number == "99902":
            return Response(b"<soap:Envelope><soap:Body><broken", media_type="text/xml")
        if number == "99903":
            return Response(
                soap.fault("Server", "ORA-00600 internal error"), status_code=500, media_type="text/xml"
            )
        if number == "99904":
            xxe = (
                b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
                b'<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>'
                b'<GetOrderStatusResponse xmlns="urn:promoops:legacy-erp:orders:v1"><ErrorMessage>'
                b"<code>100</code><description>&x;</description></ErrorMessage></GetOrderStatusResponse>"
                b"</soap:Body></soap:Envelope>"
            )
            return Response(xxe, media_type="text/xml")
        if number == "99905":
            return PlainTextResponse("Service Unavailable", status_code=503)
        if number == "99906" and next(flaky_counter) % 2 == 0:
            return PlainTextResponse("Service Unavailable", status_code=503)
        return None

    async def get_order_status(op: etree._Element) -> etree._Element | Response:
        number = soap.text(op, "referenceNumber")
        if (injected := await injected_fault(number)) is not None:
            return injected
        column = "PO_NO" if soap.text(op, "queryType") == "1" else "ORD_NO"
        async with state["pool"].acquire() as conn:
            rows = await conn.fetch(
                f"""
                SELECT h.ORD_NO, h.PO_NO, h.STAT_CD, s.STAT_DS, h.EXP_SHP_DT, h.EXP_DLV_DT, h.NOTE_TX, h.UPD_TS
                FROM ORDHDR h LEFT JOIN STSMST s ON s.STAT_CD = h.STAT_CD
                WHERE TRIM(h.{column}) = $1
                ORDER BY h.ORD_NO
                """,  # noqa: S608 - column comes from a two-value whitelist, the value is a bound parameter
                number,
            )
        if not rows:
            return error_payload("GetOrderStatusResponse", 100, f"Order {number} not found")
        payload = soap.el("GetOrderStatusResponse")
        array = soap.child(payload, "OrderStatusArray")
        status = soap.child(array, "OrderStatus")
        soap.child(status, "purchaseOrderNumber", rows[0]["po_no"].strip())
        details = soap.child(status, "OrderStatusDetailArray")
        for row in rows:
            d = soap.child(details, "OrderStatusDetail")
            soap.child(d, "factoryOrderNumber", row["ord_no"].strip())
            soap.child(d, "statusID", row["stat_cd"])
            if row["stat_ds"] is not None:
                soap.child(d, "statusName", row["stat_ds"].strip())
            ship, deliver = legacy_date(row["exp_shp_dt"]), legacy_date(row["exp_dlv_dt"])
            soap.child(d, "expectedShipDate", ship, nil=ship is None)
            soap.child(d, "expectedDeliveryDate", deliver, nil=deliver is None)
            if row["note_tx"].strip():
                soap.child(d, "additionalExplanation", row["note_tx"].strip())
            soap.child(d, "validTimestamp", legacy_timestamp(row["upd_ts"]))
        return payload

    async def get_purchase_order(op: etree._Element) -> etree._Element | Response:
        number = soap.text(op, "purchaseOrderNumber")
        if (injected := await injected_fault(number)) is not None:
            return injected
        async with state["pool"].acquire() as conn:
            headers = await conn.fetch(
                """
                SELECT h.ORD_NO, h.PO_NO, h.CUST_NO, c.CUST_NM, h.ORD_DT, h.REQ_DT, h.CUR_CD
                FROM ORDHDR h JOIN CUSMST c ON c.CUST_NO = h.CUST_NO
                WHERE TRIM(h.PO_NO) = $1 ORDER BY h.ORD_NO
                """,
                number,
            )
            if not headers:
                return error_payload("GetPurchaseOrderResponse", 100, f"PO {number} not found")
            lines = await conn.fetch(
                """
                SELECT l.LIN_NO, l.ITM_NO, l.ITM_DS, l.QTY_ORD, l.QTY_SHP, l.UNT_PRC, l.DECO_CD
                FROM ORDLIN l JOIN ORDHDR h ON h.ORD_NO = l.ORD_NO
                WHERE TRIM(h.PO_NO) = $1 ORDER BY l.ORD_NO, l.LIN_NO
                """,
                number,
            )
        head = headers[0]
        payload = soap.el("GetPurchaseOrderResponse")
        po = soap.child(payload, "PurchaseOrder")
        soap.child(po, "purchaseOrderNumber", head["po_no"].strip())
        soap.child(po, "customerNumber", head["cust_no"].strip())
        soap.child(po, "customerName", head["cust_nm"].strip())
        soap.child(po, "orderDate", legacy_date(head["ord_dt"]))
        in_hands = legacy_date(head["req_dt"])
        soap.child(po, "requestedInHandsDate", in_hands, nil=in_hands is None)
        soap.child(po, "currency", head["cur_cd"])
        items = soap.child(po, "LineItemArray")
        # Line numbers are renumbered across factory orders so they are unique per PO.
        for index, line in enumerate(lines, start=1):
            item = soap.child(items, "LineItem")
            soap.child(item, "lineNumber", index)
            soap.child(item, "itemNumber", line["itm_no"].strip())
            soap.child(item, "description", line["itm_ds"].strip())
            soap.child(item, "quantityOrdered", int(line["qty_ord"]))
            soap.child(item, "quantityShipped", int(line["qty_shp"]))
            soap.child(item, "unitPrice", line["unt_prc"])
            if line["deco_cd"].strip():
                soap.child(item, "decorationCode", line["deco_cd"].strip())
        return payload

    async def get_open_orders(op: etree._Element) -> etree._Element:
        page, size = int(soap.text(op, "pageNumber")), int(soap.text(op, "pageSize"))
        async with state["pool"].acquire() as conn:
            total = await conn.fetchval("SELECT count(*) FROM ORDHDR WHERE STAT_CD NOT IN (80, 99)")
            rows = await conn.fetch(
                """
                SELECT ORD_NO, PO_NO, STAT_CD, EXP_SHP_DT, EXP_DLV_DT, REQ_DT FROM ORDHDR
                WHERE STAT_CD NOT IN (80, 99) ORDER BY ORD_NO LIMIT $1 OFFSET $2
                """,
                size,
                (page - 1) * size,
            )
        payload = soap.el("GetOpenOrdersResponse")
        array = soap.child(payload, "OpenOrderArray")
        for row in rows:
            o = soap.child(array, "OpenOrder")
            soap.child(o, "purchaseOrderNumber", row["po_no"].strip())
            soap.child(o, "factoryOrderNumber", row["ord_no"].strip())
            soap.child(o, "statusID", row["stat_cd"])
            for tag, column in (
                ("expectedShipDate", "exp_shp_dt"),
                ("expectedDeliveryDate", "exp_dlv_dt"),
                ("requestedInHandsDate", "req_dt"),
            ):
                value = legacy_date(row[column])
                soap.child(o, tag, value, nil=value is None)
        soap.child(payload, "totalPages", max(1, -(-int(total) // size)))
        return payload

    async def submit_purchase_order(op: etree._Element) -> etree._Element:
        """Idempotent by client reference (spec 4c). Fixtures: C1008 rejects (credit hold); C1009 commits and
        then answers too late, so the caller cannot know whether the order exists."""
        reference = soap.text(op, "clientReference")
        customer = soap.text(op, "customerNumber")
        total = Decimal(soap.text(op, "orderTotal"))
        lines = op.findall(f"{{{soap.NS}}}LineItemArray/{{{soap.NS}}}LineItem")
        if customer == "C1008":
            return error_payload("SubmitPurchaseOrderResponse", 210, "Customer is on credit hold")
        parsed = [
            (
                int(soap.text(line, "lineNumber")),
                soap.text(line, "itemNumber"),
                soap.text(line, "description"),
                int(soap.text(line, "quantity")),
                Decimal(soap.text(line, "extendedAmount")),
            )
            for line in lines
        ]
        if sum((p[4] for p in parsed), Decimal(0)) != total:
            return error_payload("SubmitPurchaseOrderResponse", 220, "Order total does not match the lines")
        now = datetime.now(ERP_TZ)
        async with state["pool"].acquire() as conn, conn.transaction():
            # Serialises concurrent submissions of one reference, so a race returns the duplicate.
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", reference)
            if await conn.fetchval("SELECT 1 FROM CUSMST WHERE CUST_NO = $1", customer) is None:
                return error_payload("SubmitPurchaseOrderResponse", 100, f"Customer {customer} not found")
            existing = await conn.fetchrow(
                "SELECT ORD_NO, PO_NO, TOT_AM FROM ORDREF WHERE CLI_REF = $1 FOR UPDATE", reference
            )
            duplicate = existing is not None
            if existing is not None:
                if existing["tot_am"] != total:
                    return error_payload(
                        "SubmitPurchaseOrderResponse",
                        230,
                        "Client reference already used with different content",
                    )
                order_no, po_no = existing["ord_no"].strip(), existing["po_no"].strip()
            else:
                po_no = str(await conn.fetchval("SELECT nextval('PO_NO_SEQ')"))
                order_seq = await conn.fetchval("SELECT nextval('ORD_NO_SEQ')")
                order_no = f"F{order_seq:07d}"
                in_hands = soap.text(op, "requestedInHandsDate").replace("-", "")
                stamp = now.strftime("%Y%m%d%H%M%S")
                await conn.execute(
                    "INSERT INTO ORDHDR (ORD_NO, PO_NO, CUST_NO, ORD_DT, REQ_DT, CUR_CD, STAT_CD, UPD_TS) "
                    "VALUES ($1, $2, $3, $4, $5, $6, 10, $7)",
                    order_no, po_no, customer, now.strftime("%Y%m%d"), in_hands, soap.text(op, "currency"), stamp,
                )  # fmt: skip
                await conn.executemany(
                    "INSERT INTO ORDLIN (ORD_NO, LIN_NO, ITM_NO, ITM_DS, QTY_ORD, UNT_PRC) VALUES ($1, $2, $3, $4, $5, $6)",
                    [(order_no, n, item, desc[:40], qty, (amount / qty).quantize(Decimal("0.0001")))
                     for n, item, desc, qty, amount in parsed],
                )  # fmt: skip
                await conn.execute(
                    "INSERT INTO ORDREF (CLI_REF, ORD_NO, PO_NO, TOT_AM, CRT_TS) VALUES ($1, $2, $3, $4, $5)",
                    reference, order_no, po_no, total, stamp,
                )  # fmt: skip
        if customer == "C1009" and not duplicate:
            await asyncio.sleep(8)  # committed, but the answer arrives after the caller's deadline
        payload = soap.el("SubmitPurchaseOrderResponse")
        soap.child(payload, "purchaseOrderNumber", po_no)
        soap.child(payload, "factoryOrderNumber", order_no)
        soap.child(payload, "duplicate", "true" if duplicate else "false")
        soap.child(payload, "orderTotal", total)
        return payload

    async def find_order_by_client_reference(op: etree._Element) -> etree._Element:
        async with state["pool"].acquire() as conn:
            row = await conn.fetchrow(
                "SELECT ORD_NO, PO_NO, TOT_AM FROM ORDREF WHERE CLI_REF = $1",
                soap.text(op, "clientReference"),
            )
        payload = soap.el("FindOrderByClientReferenceResponse")
        soap.child(payload, "found", "true" if row else "false")
        if row:
            soap.child(payload, "purchaseOrderNumber", row["po_no"].strip())
            soap.child(payload, "factoryOrderNumber", row["ord_no"].strip())
            soap.child(payload, "orderTotal", row["tot_am"])
        return payload

    operations = {
        "SubmitPurchaseOrderRequest": ("SubmitPurchaseOrderResponse", submit_purchase_order),
        "FindOrderByClientReferenceRequest": (
            "FindOrderByClientReferenceResponse",
            find_order_by_client_reference,
        ),
        "GetOrderStatusRequest": ("GetOrderStatusResponse", get_order_status),
        "GetPurchaseOrderRequest": ("GetPurchaseOrderResponse", get_purchase_order),
        "GetOpenOrdersRequest": ("GetOpenOrdersResponse", get_open_orders),
    }

    async def endpoint(request: Request) -> Response:
        if request.method == "GET":
            if "wsdl" in request.query_params:
                return Response(wsdl_bytes, media_type="text/xml")
            return PlainTextResponse("Use POST for SOAP requests or ?wsdl for the contract.", status_code=405)
        try:
            raw = await _bounded_body(request)
            operation = soap.parse_request(raw, schema)
            local_name = etree.QName(operation).localname
            if local_name not in operations:
                raise soap.SoapFaultError("Client", "Unknown operation.")
            response_tag, handler = operations[local_name]
            if not authenticated(operation):
                payload: etree._Element | Response = error_payload(response_tag, 105, "Authentication failed")
            else:
                payload = await handler(operation)
        except soap.SoapFaultError as exc:
            logger.info("soap_fault", extra={"code": exc.code, "reason": exc.message})
            return Response(soap.fault(exc.code, exc.message), status_code=500, media_type="text/xml")
        except Exception:
            logger.exception("soap_server_error")
            return Response(soap.fault("Server", "Internal error."), status_code=500, media_type="text/xml")
        if isinstance(payload, Response):
            return payload
        return Response(soap.envelope(payload), media_type="text/xml; charset=utf-8")

    async def health(_: Request) -> PlainTextResponse:
        return PlainTextResponse("ok")

    return Starlette(
        routes=[Route(SOAP_PATH, endpoint, methods=["GET", "POST"]), Route("/health", health)],
        lifespan=lifespan,
    )
