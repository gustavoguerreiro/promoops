"""Product assets: metadata from our DB, bytes in object storage, access only via short-lived links."""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops.db.models import ProductAsset
from promoops.errors import DomainError
from promoops.integrations.object_storage import MAX_LINK_TTL_SECONDS, AssetIntegrityError, ObjectStorage

SOURCE_SYSTEM = "object-storage"
AssetType = Literal["SPEC_SHEET", "DECORATION_TEMPLATE", "SAMPLE_ARTWORK"]
AssetId = Annotated[
    str,
    Field(
        pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
        description="Asset ID (lower-case UUID) from list_product_assets.",
    ),
]


class AssetNotFoundError(DomainError):
    code = "ASSET_NOT_FOUND"


class AssetView(BaseModel):
    asset_id: str
    asset_type: AssetType
    filename: str
    content_type: str
    size_bytes: int
    sha256: str


class ProductAssetsResult(BaseModel):
    product_code: str
    assets: list[AssetView]
    source_system: str
    retrieved_at: datetime


class AssetLinkResult(BaseModel):
    asset_id: str
    product_code: str
    asset_type: AssetType
    filename: str
    content_type: str
    size_bytes: int
    sha256: str = Field(description="Verify the download against this checksum.")
    url: str = Field(
        description="Short-lived download link (a bearer capability: share only with the requester)."
    )
    expires_at: datetime
    source_system: str


def _utcnow() -> datetime:
    return datetime.now(UTC)


class AssetService:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        storage: ObjectStorage,
        *,
        link_ttl_seconds: int = MAX_LINK_TTL_SECONDS,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._session_factory = session_factory
        self._storage = storage
        self._ttl = min(link_ttl_seconds, MAX_LINK_TTL_SECONDS)
        self._clock = clock

    async def list_product_assets(self, product_code: str) -> ProductAssetsResult:
        async with self._session_factory() as session:
            rows = (
                (
                    await session.execute(
                        select(ProductAsset)
                        .where(ProductAsset.product_code == product_code)
                        .order_by(ProductAsset.asset_type, ProductAsset.filename)
                    )
                )
                .scalars()
                .all()
            )
        return ProductAssetsResult(
            product_code=product_code,
            assets=[
                AssetView(
                    asset_id=str(r.id),
                    asset_type=r.asset_type,  # DB CHECK constrains the values; pydantic re-validates
                    filename=r.filename,
                    content_type=r.content_type,
                    size_bytes=r.size_bytes,
                    sha256=r.sha256,
                )
                for r in rows
            ],
            source_system=SOURCE_SYSTEM,
            retrieved_at=self._clock(),
        )

    async def get_product_asset_link(self, asset_id: str) -> AssetLinkResult:
        async with self._session_factory() as session:
            row = await session.get(ProductAsset, uuid.UUID(asset_id))
        if row is None:
            raise AssetNotFoundError(f"Asset {asset_id} does not exist.")
        head = await self._storage.head(row.object_key)
        # Never hand out a link to something other than what we registered: missing, resized, same-size
        # swapped (ETag = MD5 of a single-part upload) or retyped objects are refused (review R2d-02).
        if (
            head is None
            or head.size_bytes != row.size_bytes
            or head.etag != row.etag_md5
            or head.content_type != row.content_type
        ):
            raise AssetIntegrityError("The stored file does not match its registered metadata.")
        now = self._clock()
        url = self._storage.presign_get(
            row.object_key, filename=row.filename, content_type=row.content_type, ttl_seconds=self._ttl
        )
        return AssetLinkResult(
            asset_id=str(row.id),
            product_code=row.product_code,
            asset_type=row.asset_type,
            filename=row.filename,
            content_type=row.content_type,
            size_bytes=row.size_bytes,
            sha256=row.sha256,
            url=url,
            expires_at=now + timedelta(seconds=self._ttl),
            source_system=SOURCE_SYSTEM,
        )
