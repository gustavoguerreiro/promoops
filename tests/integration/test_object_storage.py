"""Object storage against a real SeaweedFS S3 gateway with the compose identity model (AC2d-01..03)."""

import asyncio
import contextlib
import hashlib
import uuid
from datetime import UTC, datetime

import boto3
import httpx
import pytest
from botocore.client import Config
from botocore.exceptions import ClientError
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops.catalog import asset_registry
from promoops.catalog.assets import AssetNotFoundError, AssetService
from promoops.db.models import ProductAsset
from promoops.integrations.object_storage import AssetIntegrityError
from tests.conftest import STORAGE_ADMIN, STORAGE_APP, make_storage

pytestmark = pytest.mark.docker
SPEC = asset_registry.ASSETS[0]


def raw_client(endpoint: str, creds: tuple[str, str]):  # type: ignore[no-untyped-def]
    return boto3.client("s3", endpoint_url=endpoint, aws_access_key_id=creds[0], aws_secret_access_key=creds[1],
                        region_name="us-east-1", config=Config(signature_version="s3v4", s3={"addressing_style": "path"}))  # fmt: skip


async def test_presigned_link_downloads_exact_bytes_as_attachment(storage_endpoint: str) -> None:
    storage = make_storage(storage_endpoint)
    url = storage.presign_get(
        SPEC.object_key, filename=SPEC.filename, content_type=SPEC.content_type, ttl_seconds=60
    )
    async with httpx.AsyncClient() as http:
        resp = await http.get(url)
    assert resp.status_code == 200
    assert hashlib.sha256(resp.content).hexdigest() == asset_registry.sha256_hex(asset_registry.read(SPEC))
    assert resp.headers["content-disposition"] == f'attachment; filename="{SPEC.filename}"'
    assert resp.headers["content-type"] == "application/pdf"


async def test_link_expires_and_cannot_be_retargeted(storage_endpoint: str) -> None:
    storage = make_storage(storage_endpoint)
    url = storage.presign_get(
        SPEC.object_key, filename=SPEC.filename, content_type=SPEC.content_type, ttl_seconds=1
    )
    other = asset_registry.ASSETS[1].object_key
    async with httpx.AsyncClient() as http:
        assert (
            await http.get(url.replace(SPEC.object_key, other))
        ).status_code == 403  # signature covers the key
        await asyncio.sleep(2.5)
        assert (await http.get(url)).status_code == 403  # expired


@pytest.mark.parametrize(
    "operation",
    [
        lambda c: c.list_objects_v2(Bucket=asset_registry.BUCKET),
        lambda c: c.put_object(
            Bucket=asset_registry.BUCKET, Key="products/WB-100/spec_sheet/evil.pdf", Body=b"x"
        ),
        lambda c: c.delete_object(Bucket=asset_registry.BUCKET, Key=SPEC.object_key),
        lambda c: c.get_object(Bucket="other-bucket", Key="secret.txt"),
    ],
)
def test_application_identity_is_least_privilege(storage_endpoint: str, operation) -> None:  # type: ignore[no-untyped-def]
    """AC2d-03: the app identity can only read objects in the asset bucket."""
    admin = raw_client(storage_endpoint, STORAGE_ADMIN)
    with contextlib.suppress(ClientError):  # already created by a previous parametrized case
        admin.create_bucket(Bucket="other-bucket")
    admin.put_object(Bucket="other-bucket", Key="secret.txt", Body=b"s")
    with pytest.raises(ClientError) as exc_info:
        operation(raw_client(storage_endpoint, STORAGE_APP))
    assert exc_info.value.response["Error"]["Code"] in ("AccessDenied", "403")
    assert raw_client(storage_endpoint, STORAGE_APP).head_object(
        Bucket=asset_registry.BUCKET, Key=SPEC.object_key
    )


async def test_head_missing_object_is_none(storage_endpoint: str) -> None:
    assert await make_storage(storage_endpoint).head("products/WB-100/spec_sheet/missing.pdf") is None


async def test_asset_service_lists_and_links(
    storage_endpoint: str, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    service = AssetService(session_factory, make_storage(storage_endpoint))
    listed = await service.list_product_assets("WB-100")
    assert {a.asset_type for a in listed.assets} == {"SPEC_SHEET", "DECORATION_TEMPLATE", "SAMPLE_ARTWORK"}
    link = await service.get_product_asset_link(str(SPEC.asset_id))
    assert link.sha256 == asset_registry.sha256_hex(asset_registry.read(SPEC))
    assert 0 < (link.expires_at - datetime.now(UTC)).total_seconds() <= 300
    with pytest.raises(AssetNotFoundError):
        await service.get_product_asset_link(str(uuid.uuid4()))


async def test_missing_or_swapped_object_is_never_linked(
    storage_endpoint: str, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """A registered asset whose object is missing, or has a different size, yields ASSET_INTEGRITY_ERROR."""
    service = AssetService(session_factory, make_storage(storage_endpoint))
    missing_id, swapped_id = uuid.uuid4(), uuid.uuid4()
    swapped_key = "products/TEST-1/spec_sheet/swapped.pdf"
    raw_client(storage_endpoint, STORAGE_ADMIN).put_object(
        Bucket=asset_registry.BUCKET, Key=swapped_key, Body=b"x" * 10
    )
    rows = [
        ProductAsset(id=missing_id, product_code="TEST-1", asset_type="SPEC_SHEET",
                     object_key="products/TEST-1/spec_sheet/missing.pdf", filename="missing.pdf",
                     content_type="application/pdf", size_bytes=10, sha256="0" * 64, etag_md5="0" * 32,
                     created_at=datetime.now(UTC)),
        ProductAsset(id=swapped_id, product_code="TEST-1", asset_type="SPEC_SHEET", object_key=swapped_key,
                     filename="swapped.pdf", content_type="application/pdf", size_bytes=999, sha256="0" * 64,
                     etag_md5="0" * 32, created_at=datetime.now(UTC)),
    ]  # fmt: skip
    async with session_factory() as s, s.begin():
        s.add_all(rows)
    try:
        for asset_id in (missing_id, swapped_id):
            with pytest.raises(AssetIntegrityError):
                await service.get_product_asset_link(str(asset_id))
    finally:
        async with session_factory() as s, s.begin():
            await s.execute(delete(ProductAsset).where(ProductAsset.product_code == "TEST-1"))


@pytest.mark.parametrize(
    ("stored_body", "stored_type"),
    [
        (b"EVIL" + b"x" * 6, "application/pdf"),  # same size (10 bytes), different bytes -> ETag differs
        (b"y" * 10, "text/html"),  # registered bytes' size, but served as HTML
    ],
)
async def test_same_size_swap_or_retyped_object_is_never_linked(
    storage_endpoint: str,
    session_factory: async_sessionmaker[AsyncSession],
    stored_body: bytes,
    stored_type: str,
) -> None:
    """Regression for R2d-02: size alone is not integrity; ETag (MD5) and content type are compared too."""
    registered = b"y" * 10
    key = f"products/TEST-2/spec_sheet/{uuid.uuid4().hex[:8]}.pdf"
    raw_client(storage_endpoint, STORAGE_ADMIN).put_object(
        Bucket=asset_registry.BUCKET, Key=key, Body=stored_body, ContentType=stored_type
    )
    asset_id = uuid.uuid4()
    async with session_factory() as s, s.begin():
        s.add(ProductAsset(id=asset_id, product_code="TEST-2", asset_type="SPEC_SHEET", object_key=key,
                           filename=key.rsplit("/", 1)[1], content_type="application/pdf", size_bytes=10,
                           sha256=hashlib.sha256(registered).hexdigest(), etag_md5=asset_registry.md5_hex(registered),
                           created_at=datetime.now(UTC)))  # fmt: skip
    try:
        with pytest.raises(AssetIntegrityError):
            await AssetService(session_factory, make_storage(storage_endpoint)).get_product_asset_link(
                str(asset_id)
            )
    finally:
        async with session_factory() as s, s.begin():
            await s.execute(delete(ProductAsset).where(ProductAsset.product_code == "TEST-2"))


def test_list_buckets_reveals_no_names_to_the_app_identity(storage_endpoint: str) -> None:
    """R2d-07: corrects the documented caveat. ListBuckets succeeds but returns no bucket names."""
    assert raw_client(storage_endpoint, STORAGE_APP).list_buckets().get("Buckets", []) == []
