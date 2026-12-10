"""Entrypoint: ``python -m legacy_erp_sim [serve|seed]``. Configured via ERP_SIM_* environment variables."""

import asyncio
import logging
import os
import sys
from pathlib import Path

import uvicorn

from legacy_erp_sim.app import SimConfig, create_app
from legacy_erp_sim.seed import run


def _config() -> SimConfig:
    def required(name: str) -> str:
        value = os.environ.get(name)
        if not value:
            sys.exit(f"{name} is required")
        return value

    return SimConfig(
        database_dsn=required("ERP_SIM_DATABASE_DSN"),
        username=required("ERP_SIM_USERNAME"),
        password=required("ERP_SIM_PASSWORD"),
        wsdl_path=Path(required("ERP_SIM_WSDL_FILE")),
        schema_sql_path=Path(required("ERP_SIM_SCHEMA_FILE")),
    )


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    config = _config()
    if len(sys.argv) > 1 and sys.argv[1] == "seed":
        count = asyncio.run(run(config.database_dsn, config.schema_sql_path.read_text(encoding="utf-8")))
        print(f"Legacy ERP seeded: {count} factory orders.")
        return
    uvicorn.run(
        create_app(config),
        host=os.environ.get("ERP_SIM_BIND_HOST", "127.0.0.1"),
        port=int(os.environ.get("ERP_SIM_PORT", "8201")),
        log_config=None,
    )


if __name__ == "__main__":
    main()
