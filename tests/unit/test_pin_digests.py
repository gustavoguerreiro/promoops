"""The release workflow's promotion step (spec 6c, FR-6c-3)."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("pin_digests", ROOT / "scripts" / "ci" / "pin_digests.py")
assert spec and spec.loader
pin_digests = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pin_digests)

STAGING = (ROOT / "infrastructure/helm/promoops/values-staging.yaml").read_text(encoding="utf-8")
NEW = {key: "sha256:" + str(i) * 64 for i, key in enumerate(pin_digests.KEYS, start=1)}


def test_every_image_is_pinned_and_nothing_else_changes() -> None:
    out = pin_digests.pin(STAGING, NEW)
    for digest in NEW.values():
        assert out.count(digest) == 1
    assert out.replace("\n", "").count("sha256:") == STAGING.replace("\n", "").count("sha256:")
    assert len(out.splitlines()) == len(STAGING.splitlines())


def test_malformed_or_missing_digests_fail() -> None:
    with pytest.raises(ValueError, match="malformed"):
        pin_digests.pin(STAGING, NEW | {"web": "latest"})
    with pytest.raises(ValueError, match="exactly one"):
        pin_digests.pin(STAGING.replace("  web:", "  webapp:"), NEW)
