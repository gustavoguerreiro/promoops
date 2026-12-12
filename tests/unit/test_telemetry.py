"""Metrics and tracing (spec 6a): closed label sets, route templates, auth failures, opt-in tracing."""

import json
import re
import subprocess
import sys
from decimal import Decimal

import httpx
from prometheus_client import REGISTRY
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from promoops import telemetry

ALLOWED: dict[str, re.Pattern[str] | frozenset[str]] = {
    "service": telemetry.SERVICES,
    "server": telemetry.SERVICES,
    "method": frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD", "OTHER"}),
    "route": telemetry.ROUTE,
    "status_class": re.compile(r"^[1-5]xx$"),
    "reason": frozenset({"unauthenticated", "forbidden"}),
    "tool": re.compile(r"^[a-z_]{1,64}$"),
    "outcome": telemetry.OUTCOME_CODE,
    "integration": frozenset({"legacy_erp", "carrier_api", "catalog_graphql", "object_storage"}),
    "result": frozenset({"hit", "miss", "error"}),
    # Production job names come from JOB_NAMES (Celery task names); tests use their own snake_case names.
    "job_name": re.compile(r"^[a-z0-9_]{1,40}$"),
    "status": re.compile(r"^(SUCCEEDED|FAILED|SKIPPED_LOCKED|[a-z_]{2,32})$"),
    "mode": frozenset({"scripted", "anthropic"}),
    "model": re.compile(r"^[a-z0-9.-]{1,64}$"),
    "kind": frozenset({"input", "output", "cache_read"}),
}
# Values that would identify a person, an order or a request must never become labels (FR-6a-2).
FORBIDDEN_VALUE = re.compile(r"(PO-\d|PZ\d{6}|user:|[0-9a-f]{8}-[0-9a-f]{4}-|@|\d{5,})")


def promoops_samples() -> list[tuple[str, dict[str, str]]]:
    return [
        (s.name, s.labels)
        for family in REGISTRY.collect()
        if family.name.startswith("promoops_")
        for s in family.samples
    ]


def test_every_label_value_is_from_a_closed_set() -> None:
    telemetry.record_tool("orders-mcp", "get_order_status", "success", 0.01)
    telemetry.record_tool("orders-mcp", "get_order_status", "ORDER_NOT_FOUND", 0.01)
    telemetry.record_integration("legacy_erp", "ERP_UNAVAILABLE", 0.2)
    telemetry.record_cache("hit")
    telemetry.record_job("monitor_orders", "SUCCEEDED", 0.3)
    telemetry.record_agent_run(
        mode="scripted",
        model="scripted-v1",
        status="completed",
        input_tokens=0,
        output_tokens=0,
        cache_read_tokens=0,
        cost_usd=Decimal(0),
    )
    telemetry.record_agent_run(
        mode="anthropic",
        model="claude-opus-5-5",
        status="completed",
        input_tokens=10,
        output_tokens=5,
        cache_read_tokens=3,
        cost_usd=Decimal("0.0001"),
    )
    samples = promoops_samples()
    assert samples
    for name, labels in samples:
        for key, value in labels.items():
            if key == "le":  # histogram bucket bound
                continue
            assert key != "job", f"{name}: `job` collides with Prometheus' target label (R6a-01)"
            if key == "job_name" and value.startswith("test_"):
                continue  # job names made up by other tests in the same process; production uses JOB_NAMES
            allowed = ALLOWED[key]
            ok = value in allowed if isinstance(allowed, frozenset) else bool(allowed.fullmatch(value))
            assert ok, f"{name}: label {key}={value!r} is outside its allowed set"
            assert not FORBIDDEN_VALUE.search(value), f"{name}: identifying value {value!r} in label {key}"


def _app() -> Starlette:
    async def item(request: Request) -> JSONResponse:
        code = int(request.query_params.get("status", "200"))
        return JSONResponse({"id": request.path_params["item_id"]}, status_code=code)

    app = Starlette(routes=[Route("/items/{item_id}", item)])
    telemetry.instrument_app(app)
    return app


def _value(name: str, labels: dict[str, str]) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


async def test_requests_are_labelled_by_route_template_not_raw_path() -> None:
    labels = {
        "service": telemetry.service_name(),
        "method": "GET",
        "route": "/items/{item_id}",
        "status_class": "2xx",
    }
    before = _value("promoops_http_requests_total", labels)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app()), base_url="http://t") as client:
        await client.get("/items/PO-10245")
        await client.get("/items/PO-99999")
        await client.get("/nowhere/at/all")
    assert _value("promoops_http_requests_total", labels) == before + 2
    unmatched = {**labels, "route": "unmatched", "status_class": "4xx"}
    assert _value("promoops_http_requests_total", unmatched) >= 1
    assert all("PO-" not in lbl.get("route", "") for _, lbl in promoops_samples())


async def test_401_and_403_count_as_auth_failures() -> None:
    service = telemetry.service_name()
    unauth = _value("promoops_auth_failures_total", {"service": service, "reason": "unauthenticated"})
    forbidden = _value("promoops_auth_failures_total", {"service": service, "reason": "forbidden"})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app()), base_url="http://t") as client:
        await client.get("/items/1", params={"status": 401})
        await client.get("/items/1", params={"status": 403})
        await client.get("/items/1", params={"status": 403})
    assert (
        _value("promoops_auth_failures_total", {"service": service, "reason": "unauthenticated"})
        == unauth + 1
    )
    assert (
        _value("promoops_auth_failures_total", {"service": service, "reason": "forbidden"}) == forbidden + 2
    )


def test_recording_never_raises() -> None:
    telemetry.record_tool("orders-mcp", "x", "success", float("nan"))  # bad observation: swallowed
    telemetry.record_job("monitor_orders", "SUCCEEDED", -1.0)


def test_tracing_is_off_by_default_and_spans_are_no_ops() -> None:
    assert telemetry.tracing_enabled() is False
    with telemetry.span("agent.run", mode="scripted"):
        assert telemetry.current_trace_ids() is None
    from opentelemetry import trace

    # No SDK provider was installed: the API's proxy provider means no exporter, no network traffic.
    assert type(trace.get_tracer_provider()).__name__ == "ProxyTracerProvider"


def test_tracing_enabled_puts_trace_ids_in_logs() -> None:
    # A subprocess: the tracer provider is process-global and must not leak into other tests.
    code = """
import json, logging, io
from promoops import telemetry
from promoops.log import JsonFormatter
telemetry.setup("api", metrics_port=0, bind_host="", tracing_enabled=True, otlp_endpoint="http://127.0.0.1:9")
stream = io.StringIO(); handler = logging.StreamHandler(stream); handler.setFormatter(JsonFormatter())
log = logging.getLogger("t"); log.addHandler(handler); log.setLevel(logging.INFO)
with telemetry.span("agent.run", mode="scripted"):
    ids = telemetry.current_trace_ids()
    log.info("inside")
print(json.dumps({"enabled": telemetry.tracing_enabled(), "ids": ids, "line": json.loads(stream.getvalue())}))
"""
    out = subprocess.run(  # noqa: S603 - our own interpreter running a fixed snippet
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=True
    )
    result = json.loads(out.stdout.strip().splitlines()[-1])
    assert result["enabled"] is True
    trace_id, span_id = result["ids"]
    assert re.fullmatch(r"[0-9a-f]{32}", trace_id) and re.fullmatch(r"[0-9a-f]{16}", span_id)
    assert result["line"]["trace_id"] == trace_id and result["line"]["span_id"] == span_id


def test_pending_gauge_exists_only_where_it_is_set() -> None:
    # Created lazily: a process that never refreshes it (MCP servers, worker) does not export a fake 0.
    previous = telemetry._pending
    if previous is not None:
        REGISTRY.unregister(previous)
    telemetry._pending = None
    try:
        assert REGISTRY.get_sample_value("promoops_pending_approvals") is None
        telemetry.set_pending_approvals(3)
        assert REGISTRY.get_sample_value("promoops_pending_approvals") == 3
    finally:
        if telemetry._pending is not None:
            REGISTRY.unregister(telemetry._pending)
        telemetry._pending = previous
        if previous is not None:
            REGISTRY.register(previous)


def test_redaction_strips_identifiers_urls_clients_and_exceptions() -> None:
    from opentelemetry.sdk.trace import Event, ReadableSpan
    from opentelemetry.trace import SpanContext, Status, StatusCode

    ctx = SpanContext(trace_id=1, span_id=2, is_remote=False)
    span = ReadableSpan(
        name="GET /api/v1/orders/PO-10247",
        context=ctx,
        attributes={
            "http.route": "/api/v1/orders/{purchase_order_number}",
            "http.target": "/api/v1/orders/PO-10247?x=1",
            "url.full": "http://carrier-sim:8202/v1/shipments/PZ0000000003",
            "http.user_agent": "Mozilla/5.0",
            "net.peer.ip": "172.18.0.1",
            "http.request.header.authorization": ("Bearer eyJabc",),
            "mcp.note": "approval 15b6c0f3-a287-425b-b558-36b17571bbc1 for C1001, F0010248",
            "http.status_code": 404,
        },
        events=[
            Event("exception", {"exception.message": "Shipment PZ0000000003 was not found"}),
            Event("retry"),
        ],
        status=Status(
            StatusCode.ERROR, "OrderNotFound: PO-10247 [SQL] select ... [parameters] ('PO-10247',)"
        ),
    )
    clean = telemetry.redact_span(span)
    assert clean.name == "GET /api/v1/orders/{id}"
    assert clean.attributes == {
        "http.route": "/api/v1/orders/{purchase_order_number}",
        "mcp.note": "approval {id} for {id}, {id}",
        "http.status_code": 404,
    }
    assert [e.name for e in clean.events] == ["retry"]
    assert clean.status.status_code == StatusCode.ERROR and clean.status.description is None


def test_spans_record_status_and_code_not_exception_text() -> None:
    code = """
import json
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from promoops import telemetry
from promoops.errors import DomainError
mem = InMemorySpanExporter(); provider = TracerProvider(); provider.add_span_processor(SimpleSpanProcessor(mem))
trace.set_tracer_provider(provider); telemetry._tracing = True
class NotFound(DomainError):
    code = "SHIPMENT_NOT_FOUND"
try:
    with telemetry.span("mcp.tool", tool="track_shipment"):
        raise NotFound("Shipment PZ0000000003 was not found at the carrier.")
except NotFound:
    pass
[s] = mem.get_finished_spans()
print(json.dumps({"status": s.status.status_code.name, "desc": s.status.description,
                  "events": [e.name for e in s.events], "attrs": dict(s.attributes)}))
"""
    out = subprocess.run(  # noqa: S603 - our own interpreter running a fixed snippet
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=True
    )
    result = json.loads(out.stdout.strip().splitlines()[-1])
    assert result == {
        "status": "ERROR",
        "desc": None,
        "events": [],
        "attrs": {"tool": "track_shipment", "error.type": "SHIPMENT_NOT_FOUND"},
    }


async def test_each_cache_lookup_is_counted_once() -> None:
    from datetime import UTC, datetime

    from promoops.cache import ReadThroughCache
    from tests.unit.test_cache import FakeRedis, Result

    def count(result: str) -> float:
        return _value("promoops_cache_requests_total", {"result": result})

    async def load() -> Result:
        return Result(value=1, retrieved_at=datetime(2026, 12, 11, tzinfo=UTC))

    before = {r: count(r) for r in ("hit", "miss", "error")}
    await ReadThroughCache(FakeRedis()).get_or_load("k1", 30, Result, load)  # miss
    cache = ReadThroughCache(FakeRedis())
    await cache.get_or_load("k2", 30, Result, load)  # miss
    await cache.get_or_load("k2", 30, Result, load)  # hit
    await ReadThroughCache(FakeRedis(fail=True)).get_or_load("k3", 30, Result, load)  # error only
    assert {r: count(r) - before[r] for r in before} == {"hit": 1, "miss": 2, "error": 1}
