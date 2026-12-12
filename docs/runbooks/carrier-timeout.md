# Runbook: carrier integration timeout

**Impact:** shipping quotes (`calculate_shipping_cost`, `estimate_delivery_date`), shipment tracking and the shipment-exception monitor fail or slow down. A feasibility question then gets a partial answer without freight, and no quote is stored.

## Symptoms
- `carrier_api` DEGRADED (latency > 1.5 s) or DOWN on the Integrations page.
- Agent runs report `logistics` among the unavailable servers ("Partial answer" badge).

## Confirm
```promql
sum by (outcome) (rate(promoops_integration_calls_total{integration="carrier_api"}[5m]))
histogram_quantile(0.95, sum by (le) (rate(promoops_integration_call_duration_seconds_bucket{integration="carrier_api"}[5m])))
```
```bash
docker compose logs --since 10m logistics-mcp | grep '"carrier_call"'
```
**Outcome codes:**
- `CARRIER_TIMEOUT`: per-attempt timeout (`PROMOOPS_CARRIER_TIMEOUT_SECONDS`).
- `CARRIER_RATE_LIMITED`: HTTP 429; `Retry-After` is honoured up to a cap.
- `CARRIER_UNAVAILABLE`: 5xx or connection error.
- `CARRIER_BAD_RESPONSE`: the response failed schema validation.

The adapter retries each call at most `PROMOOPS_CARRIER_MAX_RETRIES` times with jitter. The whole tool call is bounded by `PROMOOPS_LOGISTICS_TOOL_TIMEOUT_SECONDS`, so a slow carrier cannot hang the agent.

## Recover
1. `docker compose restart carrier-sim`, then check `curl -s localhost:8202/health`.
2. Under sustained rate limiting, lower the request rate rather than raising retries: the retry budget is validated against the tool deadline at startup (`config.py`).
3. Quotes produced during the outage were never stored (no freight, no quote). Users simply ask again.
