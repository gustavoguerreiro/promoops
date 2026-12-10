"""Create .env from .env.example, filling __GENERATE__ placeholders with random local-only secrets.

Never overwrites an existing .env, so re-running `make bootstrap` cannot rotate secrets
under a running stack.
"""

import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def main() -> int:
    target, template = ROOT / ".env", ROOT / ".env.example"
    if target.exists():
        print(".env already exists; leaving it unchanged.")
        return 0
    lines = []
    for line in template.read_text(encoding="utf-8").splitlines():
        if line.endswith("=__GENERATE__"):
            line = line.replace("__GENERATE__", secrets.token_urlsafe(24))
        lines.append(line)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    target.chmod(0o600)  # owner-only on POSIX; best effort on Windows
    print("Created .env with freshly generated local secrets.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
