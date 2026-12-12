"""Structured JSON logging with correlation IDs and secret redaction."""

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from promoops.telemetry import current_trace_ids

correlation_id_var: ContextVar[str | None] = ContextVar("correlation_id", default=None)

# Bearer tokens, JWT-looking strings and `key=value` secrets are scrubbed from every message.
_BEARER_RE = re.compile(r"(?i)bearer\s+[A-Za-z0-9\-._~+/]+=*")
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*")
_KV_SECRET_RE = re.compile(r"(?i)\b(password|passwd|secret|client_secret|api[_-]?key|token)=([^\s&,;]+)")
# "password": "x" style (JSON / repr of dicts)
_QUOTED_SECRET_RE = re.compile(
    r"""(?i)(["'](?:password|passwd|secret|client_secret|x-api-key|api[_-]?key|token|access_token)["']\s*:\s*)["'][^"']*["']"""
)
# <password>x</password> and <ns0:password>x</ns0:password> (SOAP / XML payloads)
_XML_SECRET_RE = re.compile(
    r"(?is)(<(?:[A-Za-z0-9_-]+:)?(password|secret|client_secret|token)>)(.*?)(</(?:[A-Za-z0-9_-]+:)?\2>)"
)
_BASIC_RE = re.compile(r"(?i)basic\s+[A-Za-z0-9+/]+=*")
# scheme://user:password@host -> scheme://user:[REDACTED]@host (e.g. database URLs in error messages)
_URL_USERINFO_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://[^/\s:@]+):[^/\s@]+@")
_SENSITIVE_KEYS = frozenset(
    {"authorization", "password", "secret", "client_secret", "token", "access_token", "api_key", "x-api-key"}
)
REDACTED = "[REDACTED]"

_STANDARD_ATTRS = frozenset(
    logging.LogRecord("", 0, "", 0, "", (), None).__dict__.keys() | {"message", "asctime", "taskName"}
)


def redact(text: str) -> str:
    text = _BEARER_RE.sub(f"Bearer {REDACTED}", text)
    text = _BASIC_RE.sub(f"Basic {REDACTED}", text)
    text = _XML_SECRET_RE.sub(lambda m: f"{m.group(1)}{REDACTED}{m.group(4)}", text)
    text = _JWT_RE.sub(REDACTED, text)
    text = _URL_USERINFO_RE.sub(lambda m: f"{m.group(1)}:{REDACTED}@", text)
    text = _QUOTED_SECRET_RE.sub(lambda m: f'{m.group(1)}"{REDACTED}"', text)
    return _KV_SECRET_RE.sub(lambda m: f"{m.group(1)}={REDACTED}", text)


def _redact_value(key: str, value: Any) -> Any:
    if key.lower() in _SENSITIVE_KEYS:
        return REDACTED
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: _redact_value(str(k), v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_redact_value("", v) for v in value]
    return value


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact(record.getMessage()),
        }
        if (cid := correlation_id_var.get()) is not None:
            payload["correlation_id"] = cid
        if (ids := current_trace_ids()) is not None:
            payload["trace_id"], payload["span_id"] = ids
        for key, value in record.__dict__.items():
            if key not in _STANDARD_ATTRS and not key.startswith("_"):
                payload[key] = _redact_value(key, value)
        if record.exc_info:
            payload["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    # httpx logs full URLs at INFO; keep it quiet by default.
    # zeep logs whole SOAP envelopes (credentials included) at DEBUG: never let them through (review R2a-01).
    # botocore logs canonical requests and signatures at DEBUG, enough to rebuild presigned URLs (R2d-03).
    # anthropic logs request bodies (prompts, tool results) at DEBUG when ANTHROPIC_LOG is set.
    for noisy in (
        "httpx",
        "httpx2",
        "uvicorn.access",
        "zeep",
        "botocore",
        "boto3",
        "urllib3",
        "s3transfer",
        "anthropic",
    ):
        logging.getLogger(noisy).setLevel(logging.WARNING)
