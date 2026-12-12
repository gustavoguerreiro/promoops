"""Metrics and traces (spec 6a).

- Metrics: Prometheus families with closed, low-cardinality labels (FR-6a-2), served on an internal port.
- Traces: OpenTelemetry over OTLP/HTTP, opt-in. With tracing off, no exporter exists and nothing is sent.
- Traces leave the process through a redacting exporter: no URLs, user agents, client addresses or
  exception messages, and identifier-shaped values are masked (review R6a-02/03).
- Recording never breaks the caller: every helper swallows its own errors.
"""

import logging
import os
import re
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from decimal import Decimal
from typing import Any

from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, start_http_server
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)

_service = "unknown"
_tracing = False

# Label allow-lists (FR-6a-2). Tests assert every emitted label value matches these.
SERVICES = frozenset(
    {"api", "inventory-mcp", "orders-mcp", "logistics-mcp", "catalog-mcp", "worker", "beat", "cli", "unknown"}
)
OUTCOME_CODE = re.compile(r"^(ok|success|[a-z_]{2,32}|[A-Z][A-Z0-9_]{1,48})$")
ROUTE = re.compile(r"^(/[A-Za-z0-9_./{}-]*|unmatched)$")

HTTP_REQUESTS = Counter(
    "promoops_http_requests_total", "HTTP requests.", ["service", "method", "route", "status_class"]
)
HTTP_DURATION = Histogram(
    "promoops_http_request_duration_seconds",
    "HTTP request latency.",
    ["service", "route"],
    # Up to 180 s: agent runs take up to the agent timeout (120 s), review R6a-09.
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 180),
)
# Tool and upstream calls are bounded by 12-15 s tool deadlines: buckets reach past them, so a timeout is
# visible as such instead of landing in +Inf (review R6a-09).
_CALL_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 15, 30, 60)
AUTH_FAILURES = Counter("promoops_auth_failures_total", "Rejected requests (401/403).", ["service", "reason"])
TOOL_CALLS = Counter(
    "promoops_mcp_tool_invocations_total", "MCP tool invocations.", ["server", "tool", "outcome"]
)
TOOL_DURATION = Histogram(
    "promoops_mcp_tool_duration_seconds", "MCP tool latency.", ["server", "tool"], buckets=_CALL_BUCKETS
)
INTEGRATION_CALLS = Counter(
    "promoops_integration_calls_total",
    "Upstream integration calls (each attempt).",
    ["integration", "outcome"],
)
INTEGRATION_DURATION = Histogram(
    "promoops_integration_call_duration_seconds",
    "Upstream call latency.",
    ["integration"],
    buckets=_CALL_BUCKETS,
)
CACHE_REQUESTS = Counter("promoops_cache_requests_total", "Read-through cache lookups.", ["result"])
# `job_name`, not `job`: Prometheus reserves `job` for the scrape target and would rename ours (R6a-01).
JOB_RUNS = Counter("promoops_job_runs_total", "Background job runs.", ["job_name", "status"])
JOB_DURATION = Histogram(
    "promoops_job_duration_seconds",
    "Background job duration.",
    ["job_name"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300, 900),
)
# Created on first use, in the API only: other processes would export a meaningless constant 0, and in the
# multiprocess worker an eager label-less gauge creates a file per short-lived process (review R6a-04/08).
_pending: Gauge | None = None
AGENT_RUNS = Counter("promoops_agent_runs_total", "Agent runs.", ["mode", "status"])
LLM_TOKENS = Counter("promoops_llm_tokens_total", "LLM tokens.", ["mode", "model", "kind"])
LLM_COST = Counter("promoops_llm_estimated_cost_usd_total", "Estimated LLM cost (USD).", ["mode", "model"])


_warned = False


def _safe(fn: Callable[[], None]) -> None:
    global _warned
    try:
        fn()
    except Exception:
        # Visible once at WARNING (a systematic failure must be noticed), then quiet (review R6a-11).
        if not _warned:
            _warned = True
            logger.warning("metric_record_failed", exc_info=True)


def service_name() -> str:
    return _service


def record_tool(server: str, tool: str, outcome: str, seconds: float) -> None:
    def do() -> None:
        TOOL_CALLS.labels(server, tool, outcome).inc()
        TOOL_DURATION.labels(server, tool).observe(seconds)

    _safe(do)


def record_integration(integration: str, outcome: str, seconds: float) -> None:
    def do() -> None:
        INTEGRATION_CALLS.labels(integration, outcome).inc()
        INTEGRATION_DURATION.labels(integration).observe(seconds)

    _safe(do)


def record_cache(result: str) -> None:
    _safe(lambda: CACHE_REQUESTS.labels(result).inc())


def record_job(job: str, status: str, seconds: float | None) -> None:
    """`seconds` is None for runs that did no work (SKIPPED_LOCKED): they must not drag the durations down."""

    def do() -> None:
        JOB_RUNS.labels(job, status).inc()
        if seconds is not None:
            JOB_DURATION.labels(job).observe(seconds)

    _safe(do)


def record_agent_run(
    *,
    mode: str,
    model: str,
    status: str,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int,
    cost_usd: Decimal,
) -> None:
    def do() -> None:
        AGENT_RUNS.labels(mode, status).inc()
        # Always touch the series (even with 0), so a scripted run shows "0 tokens, $0" rather than no data.
        for kind, n in (
            ("input", input_tokens),
            ("output", output_tokens),
            ("cache_read", cache_read_tokens),
        ):
            LLM_TOKENS.labels(mode, model, kind).inc(n)
        LLM_COST.labels(mode, model).inc(float(cost_usd))

    _safe(do)


def set_pending_approvals(count: float) -> None:
    def do() -> None:
        global _pending
        if _pending is None:
            _pending = Gauge("promoops_pending_approvals", "Approval requests waiting for a decision.")
        _pending.set(count)

    _safe(do)


class MetricsMiddleware:
    """Request count and latency by route *template* (never the raw path), and 401/403 as auth failures."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        status = 500

        async def capture(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, capture)
        finally:
            route = getattr(scope.get("route"), "path", None) or (
                "/mcp" if str(scope.get("path", "")).startswith("/mcp") else "unmatched"
            )
            method = scope.get("method", "GET") if scope.get("method") in _METHODS else "OTHER"
            elapsed = time.perf_counter() - started

            def do() -> None:
                HTTP_REQUESTS.labels(_service, method, route, f"{status // 100}xx").inc()
                HTTP_DURATION.labels(_service, route).observe(elapsed)
                if status == 401:
                    AUTH_FAILURES.labels(_service, "unauthenticated").inc()
                elif status == 403:
                    AUTH_FAILURES.labels(_service, "forbidden").inc()

            _safe(do)


_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"})


def start_metrics_server(port: int, addr: str = "0.0.0.0") -> None:  # noqa: S104 - internal port, not published
    """Serve /metrics on its own port. In a multiprocess worker, serve the merged view of all children."""
    if port <= 0:
        return
    registry: CollectorRegistry | None = None
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        from prometheus_client import multiprocess

        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)  # type: ignore[no-untyped-call]
    if registry is not None:
        start_http_server(port, addr=addr, registry=registry)
    else:
        start_http_server(port, addr=addr)
    logger.info("metrics_server_started", extra={"port": port})


# ------------------------------------------------------------------------------------------------- tracing


def setup(
    service: str,
    *,
    metrics_port: int,
    bind_host: str,
    tracing_enabled: bool,
    otlp_endpoint: str,
    start_metrics: bool = True,
) -> None:
    """Call once per process, right after logging is configured."""
    global _service, _tracing
    _service = service if service in SERVICES else "unknown"
    if start_metrics:
        try:
            start_metrics_server(metrics_port, bind_host)
        except OSError:
            logger.warning("metrics_server_unavailable", extra={"port": metrics_port})
    if tracing_enabled:
        _tracing = _setup_tracing(_service, otlp_endpoint)


def setup_from_settings(service: str, settings: Any) -> None:
    setup(
        service,
        metrics_port=settings.metrics_port,
        bind_host=os.environ.get("PROMOOPS_BIND_HOST", "127.0.0.1"),
        tracing_enabled=settings.tracing_enabled,
        otlp_endpoint=settings.otlp_endpoint,
    )


def tracing_enabled() -> bool:
    return _tracing


def _setup_tracing(service: str, endpoint: str) -> bool:
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        provider = TracerProvider(resource=Resource.create({"service.name": f"promoops-{service}"}))
        exporter = RedactingSpanExporter(OTLPSpanExporter(endpoint=f"{endpoint}/v1/traces"))
        provider.add_span_processor(BatchSpanProcessor(exporter))
        trace.set_tracer_provider(provider)
        # Client spans and W3C traceparent on outgoing httpx calls (adapters, JWKS). The MCP SDK's client uses
        # its own HTTP stack and propagates context in the MCP `_meta` field instead (review R6a-07).
        HTTPXClientInstrumentor().instrument()  # type: ignore[no-untyped-call]
        logger.info("tracing_enabled", extra={"endpoint": endpoint})
        return True
    except Exception:
        logger.exception("tracing_setup_failed")
        return False


def instrument_app(app: Any, *, server_spans: bool = True) -> None:
    """Request metrics always (added last, so it runs outermost and sees every final status, including auth
    rejections). Server spans only when tracing is on, and only for FastAPI apps: they are named by route
    template, never by raw path. The MCP servers get their server spans from the MCP SDK itself, linked to
    the caller's trace through `_meta` (review R6a-02/07)."""
    app.add_middleware(MetricsMiddleware)
    if not (_tracing and server_spans):
        return
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(
        app, excluded_urls="health/live,health/ready", exclude_spans=["send", "receive"]
    )


def instrument_engine(engine: Any) -> None:
    if not _tracing:
        return
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    SQLAlchemyInstrumentor().instrument(engine=engine.sync_engine)  # type: ignore[no-untyped-call]


@contextmanager
def span(name: str, **attributes: str | int | bool) -> Iterator[None]:
    """A manual span (agent run, model turn, tool call). Attributes are names and counts, never payloads."""
    if not _tracing:
        yield
        return
    from opentelemetry import trace
    from opentelemetry.trace import Status, StatusCode

    # Exceptions are never recorded on spans: their messages can carry identifiers or SQL parameters, which
    # the logs redact and spans would not. The span gets an error status and the error's stable code (R6a-03).
    tracer = trace.get_tracer("promoops")
    with tracer.start_as_current_span(
        name, attributes=attributes, record_exception=False, set_status_on_exception=False
    ) as current:
        try:
            yield
        except BaseException as exc:
            current.set_status(Status(StatusCode.ERROR))
            current.set_attribute("error.type", str(getattr(exc, "code", type(exc).__name__)))
            raise


def current_trace_ids() -> tuple[str, str] | None:
    if not _tracing:
        return None
    from opentelemetry import trace

    ctx = trace.get_current_span().get_span_context()
    if not ctx.is_valid:
        return None
    return f"{ctx.trace_id:032x}", f"{ctx.span_id:016x}"


async def refresh_forever(load: Callable[[], Awaitable[int]], interval_seconds: float = 15.0) -> None:
    """Keep a gauge current from the database (pending approvals) without querying on the scrape thread."""
    import asyncio

    while True:
        try:
            if _tracing:
                from opentelemetry.instrumentation.utils import suppress_instrumentation

                with suppress_instrumentation():  # no root SQL trace every 15 s (review R6a-08)
                    count = await load()
            else:
                count = await load()
            set_pending_approvals(count)
        except Exception:  # noqa: BLE001
            # NaN, not the previous value: a stale count must not look current (review R6a-08).
            set_pending_approvals(float("nan"))
            logger.warning("gauge_refresh_failed")
        await asyncio.sleep(interval_seconds)


# Attributes that would carry raw paths, query strings, client identity or headers (review R6a-02).
_DROP_ATTRIBUTES = frozenset(
    {
        "http.target",
        "http.url",
        "url.full",
        "url.path",
        "url.query",
        "http.user_agent",
        "user_agent.original",
        "net.peer.ip",
        "net.peer.port",
        "net.sock.peer.addr",
        "net.sock.peer.port",
        "client.address",
        "client.port",
        "http.client_ip",
        "network.peer.address",
        "network.peer.port",
    }
)
_DROP_PREFIXES = ("http.request.header.", "http.response.header.")
# Identifier shapes in this domain: PO numbers, tracking numbers, UUIDs, customer numbers, factory orders.
IDENTIFIER = re.compile(
    r"PO-\d+|PZ\d{6,}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|\bC\d{4}\b|\bF\d{7}\b"
)


def _mask(value: Any) -> Any:
    return IDENTIFIER.sub("{id}", value) if isinstance(value, str) else value


def redact_span(span: Any) -> Any:
    """A copy of a finished span with nothing identifying: dropped attributes, masked values and name, no
    exception events, no status description (which instrumentations fill with exception text)."""
    from opentelemetry.sdk.trace import ReadableSpan
    from opentelemetry.trace import Status

    attributes = {
        key: _mask(value)
        for key, value in (span.attributes or {}).items()
        if key not in _DROP_ATTRIBUTES and not key.startswith(_DROP_PREFIXES)
    }
    return ReadableSpan(
        name=_mask(span.name),
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=attributes,
        events=[e for e in span.events if e.name != "exception"],
        links=span.links,
        kind=span.kind,
        status=Status(span.status.status_code),
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


class RedactingSpanExporter(SpanExporter):
    """Wraps the real exporter; every span is redacted before it leaves the process."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def export(self, spans: Any) -> SpanExportResult:
        result: SpanExportResult = self._inner.export([redact_span(s) for s in spans])
        return result

    def shutdown(self) -> None:
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return bool(self._inner.force_flush(timeout_millis))


def flush() -> None:
    """Export what is buffered (a forked worker child exits without running atexit hooks, review R6a-11)."""
    if not _tracing:
        return
    from opentelemetry import trace

    provider = trace.get_tracer_provider()
    if hasattr(provider, "force_flush"):
        provider.force_flush()
