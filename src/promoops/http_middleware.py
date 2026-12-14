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


class BodyLimitMiddleware:
    """Caps request bodies before routing, so an unauthenticated client cannot make the API buffer and parse
    an arbitrarily large JSON body: FastAPI reads the body before it resolves the auth dependency (review
    R7S-03). Chunked bodies without Content-Length are counted as they arrive, then replayed. Raising from
    inside `receive` would not work: FastAPI turns any body-reading exception into a generic 400."""

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app, self.max_bytes = app, max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        declared = Headers(scope=scope).get("content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > self.max_bytes):
            await self._refuse(send)
            return
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body += message.get("body", b"")
            if len(body) > self.max_bytes:
                await self._refuse(send)
                return
            if not message.get("more_body", False):
                break
        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)

    async def _refuse(self, send: Send) -> None:
        payload = json.dumps(
            {
                "type": "urn:promoops:error:payload_too_large",
                "title": "PAYLOAD_TOO_LARGE",
                "status": 413,
                "detail": f"Request body larger than {self.max_bytes} bytes.",
            }
        ).encode()
        headers = [
            (b"content-type", b"application/problem+json"),
            (b"content-length", str(len(payload)).encode()),
        ]
        await send({"type": "http.response.start", "status": 413, "headers": headers})
        await send({"type": "http.response.body", "body": payload})
