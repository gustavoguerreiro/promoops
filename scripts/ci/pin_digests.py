"""Pin image digests in an environment values file (spec 6c, FR-6c-3), from the release workflow's outputs.

    APP=sha256:... WEB=sha256:... python scripts/ci/pin_digests.py <values file>

Fails unless every image is found exactly once and every digest is well-formed: a promotion must never
silently keep an old digest.
"""

import os
import re
import sys
from pathlib import Path

KEYS = {
    "app": "APP",
    "web": "WEB",
    "legacyErp": "LEGACY_ERP",
    "carrierSim": "CARRIER_SIM",
    "catalogSim": "CATALOG_SIM",
}
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")


def pin(text: str, digests: dict[str, str]) -> str:
    for key, digest in digests.items():
        if not DIGEST.fullmatch(digest):
            raise ValueError(f"{key}: malformed digest {digest!r}")
        text, count = re.subn(
            rf'(\n  {key}:\s+\{{[^}}\n]*digest: ")sha256:[0-9a-f]{{64}}', rf"\g<1>{digest}", text
        )
        if count != 1:
            raise ValueError(f"{key}: expected exactly one image entry, found {count}")
    return text


def main() -> int:
    path = Path(sys.argv[1])
    digests = {key: os.environ.get(env, "") for key, env in KEYS.items()}
    path.write_text(pin(path.read_text(encoding="utf-8"), digests), encoding="utf-8")
    print(f"pinned {len(digests)} images in {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
