# Runbook: MCP server unavailable

**Impact:** the agent loses that server's tools. It answers with what it has and lists the server under `unavailable_servers`, so the dashboard shows "Partial answer". Other servers and the dashboard's own reads are unaffected.

## Symptoms
- A Prometheus target is down: `up{job="promoops", instance="orders-mcp:9464"} == 0`.
- Agent runs complete with `unavailable_servers` set.

## Confirm
```promql
up{job="promoops"} == 0
sum by (server) (rate(promoops_mcp_tool_invocations_total[5m]))
```
```bash
docker compose ps inventory-mcp orders-mcp logistics-mcp catalog-mcp
curl -s localhost:8102/health/ready        # 503 = the server's database check failed
docker compose logs --since 10m orders-mcp | grep -E '"(mcp_token_rejected|jwks_fetch_failed|tool_internal_error)"'
```
- `jwks_fetch_failed`: the server cannot fetch Keycloak's signing keys, so every token is rejected. Check `keycloak` first.
- `mcp_token_rejected`: tokens are rejected (wrong audience or issuer, expired). See [authorization failures](authorization-failures.md).

## Recover
1. `docker compose up -d <server> --wait`. The container health check covers liveness only (`/health/live`); readiness, including the database, is `/health/ready` (above).
2. MCP servers are stateless (`stateless_http`), so restarting loses nothing. Every tool call was already audited in `tool_invocations`.
3. If readiness fails, follow [database unavailable](database-unavailable.md).
