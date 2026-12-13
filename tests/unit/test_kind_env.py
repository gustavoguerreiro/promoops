"""The Kind Secret is built from .env in memory (spec 6b, FR-6b-5)."""

import base64
import importlib.util
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("kind_env", ROOT / "scripts" / "k8s" / "kind_env.py")
assert spec and spec.loader
kind_env = importlib.util.module_from_spec(spec)
sys.modules["kind_env"] = kind_env
spec.loader.exec_module(kind_env)


def env(**over: str) -> dict[str, str]:
    values = {k: f"value-{k.lower()}" for k in kind_env.SECRET_KEYS}
    return values | over


def decoded(manifest: dict[str, object]) -> dict[str, str]:
    data = manifest["data"]
    assert isinstance(data, dict)
    return {k: base64.b64decode(v).decode() for k, v in data.items()}


def test_secret_has_every_key_and_the_derived_urls() -> None:
    data = decoded(kind_env.secret_manifest(env()))
    assert set(data) == set(kind_env.SECRET_KEYS) | {"PROMOOPS_DATABASE_URL", "ERP_SIM_DATABASE_DSN"}
    assert (
        data["PROMOOPS_DATABASE_URL"]
        == "postgresql+asyncpg://promoops:value-postgres_password@postgres:5432/promoops"
    )


def test_passwords_are_url_quoted_in_dsns() -> None:
    data = decoded(kind_env.secret_manifest(env(POSTGRES_PASSWORD="p@ss:w/rd#1", ERP_DB_PASSWORD="a b%")))
    url = urlsplit(data["PROMOOPS_DATABASE_URL"])
    assert url.hostname == "postgres" and url.port == 5432 and url.username == "promoops"
    assert urlsplit(data["ERP_SIM_DATABASE_DSN"]).hostname == "erp-db"


def test_missing_keys_stop_with_a_clear_message() -> None:
    values = env()
    del values["CARRIER_API_KEY"]
    with pytest.raises(SystemExit, match="CARRIER_API_KEY"):
        kind_env.secret_manifest(values)
