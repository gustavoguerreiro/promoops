"""The Helm chart ships copies of files Compose mounts directly (Helm cannot read outside its chart).
They must stay identical to their sources (spec 6b)."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CHART_FILES = ROOT / "infrastructure" / "helm" / "promoops" / "files"


@pytest.mark.parametrize(
    ("copy", "source"),
    [
        ("promoops-realm.json", "infrastructure/keycloak/promoops-realm.json"),
        ("s3-identities.json.tmpl", "infrastructure/object-storage/s3-identities.json.tmpl"),
    ],
)
def test_chart_copy_matches_source(copy: str, source: str) -> None:
    assert (CHART_FILES / copy).read_bytes() == (ROOT / source).read_bytes(), (
        f"{copy} drifted: cp {source} infrastructure/helm/promoops/files/{copy}"
    )


def test_kind_values_pin_every_image_by_digest() -> None:
    import yaml

    values = yaml.safe_load(
        (ROOT / "infrastructure/helm/promoops/values-kind.yaml").read_text(encoding="utf-8")
    )
    for name, image in values["images"].items():
        assert image["digest"].startswith("sha256:") and "tag" not in image, name
