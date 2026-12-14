"""Build inputs are pinned by digest, like the deployment manifests (review R7S-06, threat K4): a re-tagged
upstream base image cannot flow silently into a release image."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILES = [
    ROOT / "Dockerfile",
    ROOT / "web" / "Dockerfile",
    *sorted((ROOT / "integrations").glob("*/Dockerfile")),
]
FROM = re.compile(r"^FROM\s+(\S+)(?:\s+AS\s+(\S+))?", re.I | re.M)
COPY_FROM = re.compile(r"^COPY\s+--from=(\S+)", re.I | re.M)


@pytest.mark.parametrize("dockerfile", DOCKERFILES, ids=lambda p: str(p.relative_to(ROOT)))
def test_external_images_are_pinned_by_digest(dockerfile: Path) -> None:
    text = dockerfile.read_text(encoding="utf-8")
    stages = {m.group(2) for m in FROM.finditer(text) if m.group(2)}
    images = [m.group(1) for m in FROM.finditer(text)] + [m.group(1) for m in COPY_FROM.finditer(text)]
    external = [i for i in images if i not in stages]
    assert external, "every Dockerfile builds from at least one external image"
    unpinned = [i for i in external if not re.search(r"@sha256:[0-9a-f]{64}$", i)]
    assert not unpinned, unpinned
