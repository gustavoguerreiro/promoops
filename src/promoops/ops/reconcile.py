"""Reconciliation job (spec 4c, FR-4c-6): ``python -m promoops.ops.reconcile`` (``make reconcile``).

Resolves executions whose outcome is unknown by asking the ERP about our client reference. Phase 5
schedules it; today it is run explicitly.
"""

import asyncio
import json
import sys
from dataclasses import asdict
from pathlib import Path

from promoops.config import get_settings
from promoops.db.session import create_engine, create_session_factory
from promoops.integrations.legacy_erp import LegacyErpClient
from promoops.integrations.resilience import RetryPolicy
from promoops.log import configure_logging
from promoops.purchasing.execution import Reconciler


async def _main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    if not settings.erp_password.get_secret_value():
        sys.exit("PROMOOPS_ERP_PASSWORD is required for reconciliation")
    engine = create_engine(settings.database_url.get_secret_value(), pool_size=2)
    erp = LegacyErpClient(
        wsdl_path=Path(settings.erp_wsdl_path),
        endpoint_url=settings.erp_endpoint_url,
        username=settings.erp_username,
        password=settings.erp_password,
        timeout_seconds=settings.erp_timeout_seconds,
        retry=RetryPolicy(max_retries=settings.erp_max_retries),
        erp_time_zone=settings.erp_time_zone,
    )
    try:
        report = await Reconciler(create_session_factory(engine), erp).run()
    finally:
        await erp.aclose()
        await engine.dispose()
    print(json.dumps({"reconciliation": asdict(report)}))
    return 0


def main() -> None:
    sys.exit(asyncio.run(_main()))


if __name__ == "__main__":
    main()
