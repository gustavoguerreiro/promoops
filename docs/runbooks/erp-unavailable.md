# Runbook: ERP unavailable

**Impact:** order status, open-order lists and PO submission fail. The rest of the platform keeps working: inventory, catalog and shipping quotes do not depend on the ERP.

## Symptoms
- The dashboard's Orders page shows "A system this page depends on is unavailable" (503, code `ERP_UNAVAILABLE` or `UPSTREAM_TIMEOUT`).
- The Integrations page shows `legacy_erp` DOWN, and an `INTEGRATION_DOWN` alert is open.
- Agent answers about orders say the order system is unavailable. Feasibility answers still work.

## Confirm
```promql
sum by (outcome) (rate(promoops_integration_calls_total{integration="legacy_erp"}[5m]))
sum by (tool, outcome) (rate(promoops_mcp_tool_invocations_total{server="orders-mcp", outcome!="success"}[5m]))
```
```bash
docker compose logs --since 10m orders-mcp worker | grep '"erp_call"' | grep -v '"outcome": "ok"'
docker compose ps legacy-erp erp-db
```
**Outcome codes** (`erp_call` log line, metric `outcome` label):
- `ERP_UNAVAILABLE`: connection refused.
- `ERP_TIMEOUT`: no answer within `PROMOOPS_ERP_TIMEOUT_SECONDS`.
- `ERP_HTTP_ERROR`: a 5xx response.
- `ERP_FAULT`: a SOAP fault.
- `ERP_AUTH_FAILED`: the service credential was rejected.
- `ERP_BAD_RESPONSE`: the response failed schema validation.

In Jaeger, search the `promoops-orders-mcp` service for spans with errors: the failing `POST` to `legacy-erp:8201` shows the duration and status.

## Recover
1. Restart the simulator and its database: `docker compose up -d legacy-erp erp-db --wait`.
2. For `ERP_AUTH_FAILED`, the simulator and its clients disagree on the service password. Both read `ERP_SERVICE_PASSWORD` from `.env` when they start, so recreate them together after any change: `docker compose up -d --force-recreate legacy-erp orders-mcp api worker`.
3. Nothing needs replaying:
   - order reads are retried by the caller;
   - the `monitor_orders` job retries with backoff, and a failed run does not resolve existing alerts;
   - the dashboard cache refills on the next read.
4. If PO submissions were in flight, follow [the uncertain-execution runbook](po-execution-uncertain.md).
