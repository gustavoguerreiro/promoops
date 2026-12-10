"""Object storage invariants that need no server: deterministic registry, key/filename validation, TTL cap,
forced response headers (spec 2d §3)."""

from urllib.parse import parse_qs, urlparse

import pytest
from botocore.exceptions import ClientError, ConnectionClosedError, EndpointConnectionError, ReadTimeoutError
from pydantic import SecretStr

from promoops.catalog import asset_registry
from promoops.integrations.object_storage import KEY_PATTERN, MAX_LINK_TTL_SECONDS, ObjectStorage


def storage() -> ObjectStorage:
    return ObjectStorage(internal_endpoint="http://internal:8333", public_endpoint="http://localhost:8333",
                         access_key="ak", secret_key=SecretStr("sk"), bucket="promoops-assets")  # fmt: skip


def test_registry_is_deterministic_and_keys_are_safe() -> None:
    ids = [a.asset_id for a in asset_registry.ASSETS]
    assert len(set(ids)) == len(ids)
    for a in asset_registry.ASSETS:
        assert KEY_PATTERN.fullmatch(a.object_key), a.object_key


def test_registry_ids_are_uuid5_of_key() -> None:
    import uuid

    a = asset_registry.ASSETS[0]
    assert a.asset_id.version == 5 and a.asset_id == uuid.uuid5(asset_registry._NAMESPACE, a.object_key)


def test_presign_caps_ttl_and_forces_download_headers() -> None:
    url = storage().presign_get("products/WB-100/spec_sheet/wb-100-spec-sheet.pdf", filename="wb-100-spec-sheet.pdf",
                                content_type="application/pdf", ttl_seconds=86_400)  # fmt: skip
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    assert parsed.netloc == "localhost:8333"  # signed for the public host, not the internal one
    assert query["X-Amz-Expires"] == [str(MAX_LINK_TTL_SECONDS)]
    assert query["response-content-disposition"] == ['attachment; filename="wb-100-spec-sheet.pdf"']
    assert query["response-content-type"] == ["application/pdf"]


@pytest.mark.parametrize(
    "key",
    [
        "../etc/passwd",
        "products/WB-100/spec_sheet/../../other",
        "other-bucket/x",
        "products/WB-100/spec_sheet/",
        "",
    ],
)
def test_keys_outside_the_registry_shape_are_refused(key: str) -> None:
    with pytest.raises(ValueError, match="key"):
        storage().presign_get(key, filename="x.pdf", content_type="application/pdf", ttl_seconds=60)


@pytest.mark.parametrize("filename", ['x.pdf"; inline; x="', "a/b.pdf", "X.PDF", "x" * 200])
def test_header_injection_through_filename_refused(filename: str) -> None:
    with pytest.raises(ValueError, match="filename"):
        storage().presign_get("products/WB-100/spec_sheet/wb-100-spec-sheet.pdf", filename=filename,
                              content_type="application/pdf", ttl_seconds=60)  # fmt: skip


# ------------------------------------------------------- regressions from docs/reviews/phase-2d-review.md


def test_presign_signature_never_reaches_debug_logs() -> None:
    """R2d-03: botocore logs canonical requests and signatures at DEBUG; our logging config silences it."""
    import io
    import logging

    from promoops.log import configure_logging

    configure_logging("DEBUG")
    stream = io.StringIO()
    logging.getLogger().handlers[0].stream = stream  # type: ignore[attr-defined]
    try:
        url = storage().presign_get("products/WB-100/spec_sheet/wb-100-spec-sheet.pdf",
                                    filename="wb-100-spec-sheet.pdf", content_type="application/pdf", ttl_seconds=60)  # fmt: skip
        signature = parse_qs(urlparse(url).query)["X-Amz-Signature"][0]
        assert signature not in stream.getvalue()
    finally:
        configure_logging("INFO")


class _FailingClient:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def head_object(self, **_: object) -> dict[str, object]:
        raise self.error


@pytest.mark.parametrize(
    ("error", "expected_code"),
    [
        (
            ClientError(
                {"Error": {"Code": "AccessDenied"}, "ResponseMetadata": {"HTTPStatusCode": 403}}, "HeadObject"
            ),
            "STORAGE_ERROR",
        ),
        (EndpointConnectionError(endpoint_url="http://x"), "STORAGE_UNAVAILABLE"),
        (ConnectionClosedError(endpoint_url="http://x"), "STORAGE_UNAVAILABLE"),
        (ReadTimeoutError(endpoint_url="http://x"), "STORAGE_UNAVAILABLE"),
    ],
)
async def test_head_error_mapping(error: Exception, expected_code: str) -> None:
    """R2d-06: storage failures map to stable upstream codes, never to raw botocore errors."""
    from promoops.integrations.object_storage import StorageError

    s = storage()
    s._internal = _FailingClient(error)  # type: ignore[assignment]
    with pytest.raises(StorageError) as exc_info:
        await s.head("products/WB-100/spec_sheet/wb-100-spec-sheet.pdf")
    assert exc_info.value.code == expected_code and exc_info.value.audit_outcome == "upstream_error"


async def test_head_404_is_none() -> None:
    s = storage()
    s._internal = _FailingClient(  # type: ignore[assignment]
        ClientError({"Error": {"Code": "404"}, "ResponseMetadata": {"HTTPStatusCode": 404}}, "HeadObject")
    )
    assert await s.head("products/WB-100/spec_sheet/wb-100-spec-sheet.pdf") is None
