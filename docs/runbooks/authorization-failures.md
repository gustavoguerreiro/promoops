# Runbook: elevated authorization failures

**Impact:** depends on the cause.
- An expired or rotated signing key, or a wrong issuer, locks everyone out.
- A misconfigured client or role mapping blocks one flow.
- A spike from a single client may be probing.

## Symptoms
- `promoops_auth_failures_total` rate above its baseline (normally near zero).
- Users see "Your session has expired" (401) or "You don't have access to this" (403) in the dashboard.

## Confirm
```promql
sum by (service, reason) (rate(promoops_auth_failures_total[5m]))
sum by (server, tool) (rate(promoops_mcp_tool_invocations_total{outcome="forbidden"}[5m]))
```
The metric counts refusals by HTTP status only (`reason` = `unauthenticated` for 401, `forbidden` for 403), across every service, including the MCP SDK's own transport rejections. The API logs why for each of its refusals (`api_request_refused` with the stable `error_code`):
```bash
docker compose logs --since 15m api | grep '"api_request_refused"'      # error_code: UNAUTHENTICATED, FORBIDDEN, HUMAN_TOKEN_REQUIRED, ...
docker compose logs --since 15m api inventory-mcp orders-mcp | grep -E '"(api_token_rejected|mcp_token_rejected|jwks_fetch_failed)"'
docker compose exec postgres psql -U promoops -d promoops -c "select server_name,tool_name,client_id,count(*) from tool_invocations where outcome='forbidden' and occurred_at > now() - interval '1 hour' group by 1,2,3 order by 4 desc;"
```
**Reading it:**
- **401 everywhere at once:** suspect Keycloak (down, restarted with new keys, or a changed `KC_HOSTNAME`, which changes the token `iss`). Look for `jwks_fetch_failed`.
- **403 with `error_code` FORBIDDEN** (and a `WWW-Authenticate: ... insufficient_scope` header): a role-gated scope is missing from that user's role, or the client did not request it (realm `scopeMappings`).
- **403 `HUMAN_TOKEN_REQUIRED`:** a machine client is calling the dashboard API. That is expected to fail.
- **403 from a business rule** (e.g. self-approval) also counts here. The `error_code` in `api_request_refused` tells it apart.
- **One `client_id` or subject with many `forbidden` tool calls:** possible probing or a compromised agent. The tools refused it and every attempt is in `tool_invocations`.

## Recover
1. Keycloak: `docker compose up -d keycloak --wait`. Services refresh JWKS on an unknown `kid`, rate-limited.
2. Realm drift: the realm is code (`infrastructure/keycloak/promoops-realm.json`); recreating Keycloak re-imports it.
3. Suspected abuse: disable the client or user in Keycloak. Tokens are short-lived (5 min), so access ends quickly. Then review the audit rows above.
