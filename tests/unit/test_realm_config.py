"""Realm-as-code sanity checks (spec 4a): things Keycloak only reports by refusing to start."""

import json
import pathlib
from collections.abc import Iterator
from typing import Any

REALM = pathlib.Path(__file__).resolve().parents[2] / "infrastructure" / "keycloak" / "promoops-realm.json"


def _strings(node: Any, key: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(node, dict):
        for k, v in node.items():
            yield from _strings(v, k)
    elif isinstance(node, list):
        for item in node:
            yield from _strings(item, key)
    elif isinstance(node, str):
        yield key, node


def test_descriptions_and_names_fit_keycloak_columns() -> None:
    # Keycloak stores these in VARCHAR(255); a longer value aborts the realm import (seen in 4a).
    realm = json.loads(REALM.read_text(encoding="utf-8"))
    too_long = [(k, v[:40]) for k, v in _strings(realm) if k in {"description", "name"} and len(v) > 255]
    assert too_long == []


def test_role_gating_matches_spec_4a() -> None:
    realm = json.loads(REALM.read_text(encoding="utf-8"))
    gates = {m["clientScope"]: set(m["roles"]) for m in realm["scopeMappings"]}
    assert gates["orders:read"] == {"sales_rep", "support_agent", "ops_manager", "svc_reader"}
    assert gates["catalog:read"] == {"sales_rep", "support_agent", "ops_manager", "svc_reader"}
    assert "svc_reader" not in gates["agent:run"] and "auditor" not in gates["agent:run"]
    users = {u["username"]: u.get("realmRoles", []) for u in realm["users"]}
    assert users["andy.auditor"] == ["auditor"]
    # Every password is a generated placeholder; nothing secret is committed.
    for user in realm["users"]:
        for cred in user.get("credentials", []):
            assert cred["value"] == "${DEMO_USERS_PASSWORD}"
    # Exactly one password-grant client, and it says TEST ONLY (review R4a-05); brute-force protection on.
    direct = [c["clientId"] for c in realm["clients"] if c.get("directAccessGrantsEnabled")]
    assert direct == ["promoops-e2e-login"]
    assert next(c for c in realm["clients"] if c["clientId"] == "promoops-e2e-login")["name"].startswith(
        "TEST ONLY"
    )
    assert realm["bruteForceProtected"] is True
    exchangers = [
        c["clientId"]
        for c in realm["clients"]
        if c.get("attributes", {}).get("standard.token.exchange.enabled") == "true"
    ]
    assert exchangers == ["promoops-agent"]
    web = next(c for c in realm["clients"] if c["clientId"] == "promoops-web")
    assert web["publicClient"] and not web["directAccessGrantsEnabled"]
    assert web["attributes"]["pkce.code.challenge.method"] == "S256"
