"""Create .env from .env.example, filling __GENERATE__ placeholders with random local-only secrets.

Never overwrites existing values, so re-running `make bootstrap` cannot rotate secrets under a running
stack; keys added to .env.example later are appended to an existing .env.
"""

import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def main() -> int:
    target, template = ROOT / ".env", ROOT / ".env.example"
    existing = target.read_text(encoding="utf-8").splitlines() if target.exists() else []
    present = {line.split("=", 1)[0] for line in existing if "=" in line and not line.startswith("#")}
    added: list[str] = []
    for line in template.read_text(encoding="utf-8").splitlines():
        key = line.split("=", 1)[0] if "=" in line and not line.startswith("#") else None
        if existing and (key is None or key in present):
            continue
        if key is not None and key in present:
            continue  # a key repeated in the template is generated once
        if line.endswith("=__GENERATE__"):
            line = line.replace("__GENERATE__", secrets.token_urlsafe(24))
        if key is not None:
            present.add(key)
        added.append(line)
    if existing and not added:
        print(".env is up to date; leaving it unchanged.")
        return 0
    target.write_text("\n".join(existing + added) + "\n", encoding="utf-8")
    target.chmod(0o600)  # owner-only on POSIX; best effort on Windows
    keys = [ln.split("=", 1)[0] for ln in added if "=" in ln and not ln.startswith("#")]
    print(f"{'Updated' if existing else 'Created'} .env; generated: {', '.join(keys)}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
