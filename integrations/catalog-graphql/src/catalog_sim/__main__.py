"""Entrypoint: ``python -m catalog_sim``. Configured via CATALOG_SIM_* environment variables."""

import os
import sys

import uvicorn

from catalog_sim.app import SimConfig, create_app


def main() -> None:
    api_key = os.environ.get("CATALOG_SIM_API_KEY")
    if not api_key:
        sys.exit("CATALOG_SIM_API_KEY is required")
    uvicorn.run(
        create_app(
            SimConfig(api_key=api_key, introspection=os.environ.get("CATALOG_SIM_INTROSPECTION") == "1")
        ),
        host=os.environ.get("CATALOG_SIM_BIND_HOST", "127.0.0.1"),
        port=int(os.environ.get("CATALOG_SIM_PORT", "8203")),
        log_config=None,
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
