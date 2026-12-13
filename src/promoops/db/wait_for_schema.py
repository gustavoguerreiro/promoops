"""Wait until the database schema is at the Alembic head (spec 6b, FR-6b-4).

Kubernetes has no `depends_on: service_completed_successfully`: services can start before the migration Job
has run. Each application pod runs this as an init container, so it starts only against the schema it was
built for. It never migrates anything itself (one migrator, no races).

    python -m promoops.db.wait_for_schema [--timeout 300] [--allow-newer]

Rollback: after rolling back to an image that predates a migration, the database is at a revision this image
does not know. By default that blocks the pod (safe). `--allow-newer` accepts it, which is correct only if
migrations follow expand/contract (old code keeps working on the expanded schema); see KNOWN_LIMITATIONS.
"""

import argparse
import asyncio
import sys
import time
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text

from promoops.config import get_settings
from promoops.db.session import create_engine

ROOT = Path(__file__).resolve().parents[3]


def _scripts(alembic_ini: Path = ROOT / "alembic.ini") -> ScriptDirectory:
    config = Config(str(alembic_ini))
    config.set_main_option("script_location", str(ROOT / "database" / "migrations"))
    return ScriptDirectory.from_config(config)


def expected_heads() -> set[str]:
    return set(_scripts().get_heads())


def known_revisions() -> set[str]:
    return {rev.revision for rev in _scripts().walk_revisions()}


def schema_ok(current: set[str], heads: set[str], known: set[str], *, allow_newer: bool) -> bool:
    """At this image's head; or, only when allowed, at revisions this image has never heard of (a newer
    image migrated the database and this one is a rollback). Behind (a known, older revision) is never ok."""
    if current == heads:
        return True
    return allow_newer and bool(current) and not (current & known)


async def current_versions(database_url: str) -> set[str]:
    engine = create_engine(database_url, pool_size=1)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(text("SELECT version_num FROM alembic_version"))
            return {r[0] for r in rows}
    finally:
        await engine.dispose()


async def wait(timeout_seconds: float, interval_seconds: float = 3.0, *, allow_newer: bool = False) -> bool:
    heads, known = expected_heads(), known_revisions()
    url = get_settings().database_url.get_secret_value()
    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            current = await current_versions(url)
            if schema_ok(current, heads, known, allow_newer=allow_newer):
                print(f"schema at {sorted(current)} (this image: {sorted(heads)})", flush=True)
                return True
            status = f"at {sorted(current) or 'nothing'}, waiting for {sorted(heads)}"
        except Exception as exc:  # noqa: BLE001 - database not up yet, or table missing before the first run
            status = f"not ready ({type(exc).__name__})"
        if time.monotonic() >= deadline:
            print(f"schema still {status} after {timeout_seconds:g}s", file=sys.stderr, flush=True)
            return False
        print(f"schema {status}", flush=True)
        await asyncio.sleep(interval_seconds)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument(
        "--allow-newer", action="store_true", help="accept a schema migrated by a newer image"
    )
    args = parser.parse_args()
    return 0 if asyncio.run(wait(args.timeout, allow_newer=args.allow_newer)) else 1


if __name__ == "__main__":
    sys.exit(main())
