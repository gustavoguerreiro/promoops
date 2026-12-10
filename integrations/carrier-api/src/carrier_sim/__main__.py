"""Entrypoint: ``python -m carrier_sim``. Configured via CARRIER_SIM_* environment variables."""

import os
import sys

import uvicorn

from carrier_sim.app import SimConfig, create_app


def main() -> None:
    api_key = os.environ.get("CARRIER_SIM_API_KEY")
    if not api_key:
        sys.exit("CARRIER_SIM_API_KEY is required")
    uvicorn.run(
        create_app(SimConfig(api_key=api_key)),
        host=os.environ.get("CARRIER_SIM_BIND_HOST", "127.0.0.1"),
        port=int(os.environ.get("CARRIER_SIM_PORT", "8202")),
        log_config=None,
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
