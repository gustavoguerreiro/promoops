"""Resilience primitives shared by integration adapters: retry policy, retryable errors, bounded reads."""

import random
from dataclasses import dataclass

import httpx

# Connection-level failures worth retrying. Other httpx transport errors (unsupported protocol, local protocol
# or proxy errors) are configuration bugs: retrying them only hides the problem (review R2a-05).
RETRYABLE_TRANSPORT_ERRORS = (
    httpx.ConnectError,
    httpx.ReadError,
    httpx.WriteError,
    httpx.RemoteProtocolError,
)
RETRYABLE_HTTP_STATUS = frozenset({502, 503, 504})


@dataclass(frozen=True)
class RetryPolicy:
    """Bounded exponential backoff with full jitter. Applies only to idempotent reads."""

    max_retries: int = 2
    base_delay_seconds: float = 0.2
    max_delay_seconds: float = 2.0

    def delay(self, attempt: int, rng: random.Random) -> float:
        return rng.uniform(0, min(self.max_delay_seconds, self.base_delay_seconds * (2**attempt)))


# Adapters ask upstreams for uncompressed bodies: a compressed body defeats any size cap (a small gzip
# "bomb" inflates to megabytes in one synchronous call), so compressed responses are refused (review R2b-01).
IDENTITY_ENCODING = {"Accept-Encoding": "identity"}


class ResponseTooLargeError(Exception):
    pass


class UnexpectedContentEncodingError(Exception):
    pass


async def read_capped(response: httpx.Response, max_bytes: int) -> bytes:
    """Read a streamed, *uncompressed* body, refusing anything over `max_bytes` (declared or actual)."""
    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    if encoding not in ("", "identity"):
        raise UnexpectedContentEncodingError
    declared = response.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > max_bytes:
        raise ResponseTooLargeError
    if response.is_stream_consumed:
        # Already buffered in memory (in-process transports): the encoding check above still applies.
        if len(response.content) > max_bytes:
            raise ResponseTooLargeError
        return response.content
    body = bytearray()
    async for chunk in response.aiter_raw():  # raw: never decompressed, so the cap is a real bound
        body += chunk
        if len(body) > max_bytes:
            raise ResponseTooLargeError
    return bytes(body)
