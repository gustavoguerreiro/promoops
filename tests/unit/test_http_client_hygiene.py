"""Service HTTP clients ignore proxy environment variables (review R7S-07, threat X3): a proxy injected into
a pod must not see client secrets or users' tokens, nor serve signing keys. The demo CLI is exempt: it runs
on a developer's machine, where a proxy is the user's own choice."""

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "promoops"
CLIENT_CALL = re.compile(r"httpx2?\.AsyncClient\((?P<args>[^()]*(?:\([^()]*\)[^()]*)*)\)", re.S)


def test_every_service_http_client_sets_trust_env_false() -> None:
    offenders = []
    for path in SRC.rglob("*.py"):
        if path.name == "demo.py":
            continue
        for match in CLIENT_CALL.finditer(path.read_text(encoding="utf-8")):
            if "trust_env=False" not in match.group("args"):
                line = path.read_text(encoding="utf-8")[: match.start()].count("\n") + 1
                offenders.append(f"{path.relative_to(SRC)}:{line}")
    assert not offenders, offenders
