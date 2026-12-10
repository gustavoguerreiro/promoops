"""Single source of truth for the synthetic product assets: used by both the DB seed (metadata) and the
storage seed (upload). Object keys and IDs are derived deterministically here, never from callers."""

import hashlib
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

AssetType = Literal["SPEC_SHEET", "DECORATION_TEMPLATE", "SAMPLE_ARTWORK"]
BUCKET = "promoops-assets"
_NAMESPACE = uuid.UUID("6f1e5d2a-9c0b-4d8e-8a51-3b7c0e2f4a19")


@dataclass(frozen=True)
class AssetDefinition:
    product_code: str
    asset_type: AssetType
    relative_path: str  # under the assets directory
    content_type: str

    @property
    def filename(self) -> str:
        return Path(self.relative_path).name

    @property
    def object_key(self) -> str:
        return f"products/{self.product_code}/{self.asset_type.lower()}/{self.filename}"

    @property
    def asset_id(self) -> uuid.UUID:
        return uuid.uuid5(_NAMESPACE, self.object_key)


ASSETS: tuple[AssetDefinition, ...] = (
    AssetDefinition("WB-100", "SPEC_SHEET", "WB-100/wb-100-spec-sheet.pdf", "application/pdf"),
    AssetDefinition("WB-100", "DECORATION_TEMPLATE", "WB-100/wb-100-wrap-template.pdf", "application/pdf"),
    AssetDefinition("WB-100", "SAMPLE_ARTWORK", "WB-100/wb-100-sample-artwork.png", "image/png"),
    AssetDefinition("MUG-200", "SPEC_SHEET", "MUG-200/mug-200-spec-sheet.pdf", "application/pdf"),
    AssetDefinition("MUG-200", "SAMPLE_ARTWORK", "MUG-200/mug-200-sample-artwork.png", "image/png"),
    AssetDefinition("TUM-500", "SPEC_SHEET", "TUM-500/tum-500-spec-sheet.pdf", "application/pdf"),
)


def assets_dir() -> Path:
    return Path(os.environ.get("PROMOOPS_ASSETS_DIR", "database/assets"))


def read(definition: AssetDefinition, base: Path | None = None) -> bytes:
    return ((base or assets_dir()) / definition.relative_path).read_bytes()


def sha256_hex(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def md5_hex(content: bytes) -> str:
    """S3 ETag of a single-part upload; integrity comparison only, not a security hash."""
    return hashlib.md5(content, usedforsecurity=False).hexdigest()
