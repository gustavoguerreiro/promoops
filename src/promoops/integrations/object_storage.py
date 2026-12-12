"""S3-compatible object storage adapter (spec 2d). Amazon S3 in the cloud, SeaweedFS locally (ADR-0008).

- Two clients: `internal` (network calls from inside the cluster) and `public` (presigning only; local
  computation). SigV4 covers the Host header, so URLs must be signed for the host the user will reach.
- Keys come from our database (asset_registry), and are re-validated here; nothing caller-supplied
  reaches S3 as a key, bucket or URL.
- Presigned URLs are bearer capabilities: never logged.
"""

import asyncio
import logging
import re
import time
from dataclasses import dataclass

import boto3
from botocore.client import Config
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    ConnectionClosedError,
    ConnectionError,
    ConnectTimeoutError,
    ReadTimeoutError,
)
from pydantic import SecretStr

from promoops import telemetry
from promoops.errors import DomainError

logger = logging.getLogger(__name__)

KEY_PATTERN = re.compile(r"products/[A-Z0-9-]+/[a-z_]+/[a-z0-9._-]+")
FILENAME_PATTERN = re.compile(r"[a-z0-9._-]{1,128}")
MAX_LINK_TTL_SECONDS = 300


class StorageError(DomainError):
    code = "STORAGE_ERROR"
    audit_outcome = "upstream_error"


class StorageUnavailableError(StorageError):
    code = "STORAGE_UNAVAILABLE"


class AssetIntegrityError(StorageError):
    code = "ASSET_INTEGRITY_ERROR"


@dataclass(frozen=True)
class ObjectHead:
    size_bytes: int
    content_type: str | None
    etag: str | None  # without surrounding quotes


class ObjectStorage:
    def __init__(
        self,
        *,
        internal_endpoint: str,
        public_endpoint: str,
        access_key: str,
        secret_key: SecretStr,
        bucket: str,
        region: str = "us-east-1",
        timeout_seconds: float = 2.0,
    ) -> None:
        self._bucket = bucket
        config = Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            connect_timeout=timeout_seconds,
            read_timeout=timeout_seconds,
            retries={"max_attempts": 2, "mode": "standard"},
            # Empty dict = no proxies: environment proxy settings must not apply to signed requests (R2d-08).
            proxies={},
        )
        session = boto3.session.Session()

        def make(endpoint: str):  # type: ignore[no-untyped-def]
            return session.client(
                "s3",
                endpoint_url=endpoint,
                aws_access_key_id=access_key,
                aws_secret_access_key=secret_key.get_secret_value(),
                region_name=region,
                config=config,
            )

        self._internal = make(internal_endpoint)
        self._public = make(public_endpoint)

    @staticmethod
    def _check_key(key: str) -> None:
        if not KEY_PATTERN.fullmatch(key):  # defence in depth: keys are server-generated
            raise ValueError("invalid object key")

    async def head(self, key: str) -> ObjectHead | None:
        """Object metadata, or None if the object does not exist."""
        self._check_key(key)
        started = time.perf_counter()
        try:
            response = await asyncio.to_thread(self._internal.head_object, Bucket=self._bucket, Key=key)
        except ClientError as exc:
            status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            if status == 404:
                telemetry.record_integration("object_storage", "ok", time.perf_counter() - started)
                return None
            telemetry.record_integration("object_storage", "STORAGE_ERROR", time.perf_counter() - started)
            logger.error("storage_head_failed", extra={"status": status})
            raise StorageError("The object store rejected the request.") from None
        except (ConnectionError, ConnectTimeoutError, ReadTimeoutError, ConnectionClosedError):
            telemetry.record_integration(
                "object_storage", "STORAGE_UNAVAILABLE", time.perf_counter() - started
            )
            raise StorageUnavailableError("The object store is unreachable.") from None
        except BotoCoreError:
            telemetry.record_integration("object_storage", "STORAGE_ERROR", time.perf_counter() - started)
            logger.error("storage_client_error")
            raise StorageError("The object store request failed.") from None
        telemetry.record_integration("object_storage", "ok", time.perf_counter() - started)
        etag = response.get("ETag")
        return ObjectHead(
            size_bytes=int(response["ContentLength"]),
            content_type=response.get("ContentType"),
            etag=etag.strip('"') if isinstance(etag, str) else None,
        )

    def presign_get(self, key: str, *, filename: str, content_type: str, ttl_seconds: int) -> str:
        """Short-lived GET URL. Response headers are forced so the browser downloads the file as the
        registered type and never renders it inline (stored HTML/SVG cannot execute in our origin)."""
        self._check_key(key)
        if not FILENAME_PATTERN.fullmatch(filename):
            raise ValueError("invalid filename")
        url: str = self._public.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self._bucket,
                "Key": key,
                "ResponseContentDisposition": f'attachment; filename="{filename}"',
                "ResponseContentType": content_type,
            },
            ExpiresIn=min(ttl_seconds, MAX_LINK_TTL_SECONDS),
        )
        return url
