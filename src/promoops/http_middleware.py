"""Pure-ASGI middleware shared by the API and the MCP servers: correlation IDs and access logging.

Pure ASGI (not BaseHTTPMiddleware) so that streaming responses are not buffered and context variables
propagate into request handlers.
"""

import json
import logging
import re
import time
import uuid

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from promoops.log import correlation_id_var

logger = logging.getLogger("promoops.access")

CORRELATION_HEADER = "x-correlation-id"
_VALID_CORRELATION_ID = re.compile(r"^[A-Za-z0-9-]{8,64}$")


class CorrelationIdMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = Headers(scope=scope).get(CORRELATION_HEADER)
        # Client-supplied IDs are accepted only if they are well-formed, so they cannot inject log content.
        correlation_id = incoming if incoming and _VALID_CORRELATION_ID.match(incoming) else str(uuid.uuid4())
        token = correlation_id_var.set(correlation_id)
        started = time.perf_counter()
        status_code = 500
        response_started = False

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                status_code = message["status"]
                response_started = True
                MutableHeaders(scope=message).append(CORRELATION_HEADER, correlation_id)
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            # Last-resort handler: log the detail, return an opaque problem document with the correlation ID.
            logger.exception("unhandled_exception")
            if response_started:
                raise
            body = json.dumps(
                {
                    "type": "urn:promoops:error:internal_error",
                    "title": "INTERNAL_ERROR",
                    "status": 500,
                    "detail": "Unexpected failure.",
                    "correlation_id": correlation_id,
                }
            ).encode()
            await send_wrapper(
                {
                    "type": "http.response.start",
                    "status": 500,
                    "headers": [(b"content-type", b"application/problem+json")],
                }
            )
            await send_wrapper({"type": "http.response.body", "body": body})
        finally:
            logger.info(
                "http_request",
                extra={
                    "method": scope["method"],
                    "path": scope["path"],
                    "status": status_code,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                },
            )
            correlation_id_var.reset(token)
