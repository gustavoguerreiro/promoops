# API Contracts (FastAPI `api` service)

Status:
- Phase 1 endpoints: **Specified and implemented**.
- All other endpoints: **Planned**, to be finalized per feature.

OpenAPI is generated at `/openapi.json` and rendered at `/docs`.

## Conventions

| Concern | Rule |
|---|---|
| Auth | `Authorization: Bearer <JWT>` validated like the MCP servers, with audience `promoops-api` |
| Errors | RFC 9457 `application/problem+json`: `{type, title, status, detail, correlation_id}`. Never stack traces or SQL |
| Correlation | `X-Correlation-ID` is accepted if it matches `^[A-Za-z0-9-]{8,64}$`; otherwise a UUID4 is generated. It is echoed in the response and logged |
| Status codes | 400 malformed request, 401 missing/invalid token, 403 insufficient scope, 404 unknown resource or route, 422 schema violation, 500 unexpected, 504 timeout. **All** error responses, including routing 404/405, are problem+json |
| Versioning | `/api/v1/...`. Additive changes only within v1 |
| Pagination (list endpoints, Phase 2+) | `limit` (1–100, default 25) + opaque `cursor` |

## Phase 1

### `GET /health/live`
Always returns `200 {"status":"ok"}` while the process runs. No auth. No dependencies.

### `GET /health/ready`
Returns `200` if `SELECT 1` succeeds within 1 s, otherwise `503`. No auth. Body: `{"status":"ready"|"not_ready","checks":{"database":"ok"|"error"}}`. Error details are not exposed.

### `GET /api/v1/inventory/availability`
Query parameters: `sku`, `quantity`, `warehouse_codes` (repeatable, ≤ 10; same name as the MCP argument), `allow_split_shipment` (default true). Unknown parameters are rejected with 422. The same validation rules as the MCP tool apply.
- Scope: `inventory:read`.
- Response 200: identical shape to the MCP `StockAvailabilityResult`. Both are produced by the same service and Pydantic model.
- 404 `SKU_NOT_FOUND` / `UNKNOWN_WAREHOUSE`; 409 `SKU_DISCONTINUED`; 504 `TIMEOUT`.

## Planned (Phase 2–5)

`GET /api/v1/products`, `GET /api/v1/orders`, `GET /api/v1/orders/{id}`, `GET /api/v1/shipments`, `POST /api/v1/quotes`, `POST /api/v1/order-drafts`, `POST /api/v1/approval-requests`, `POST /api/v1/approvals/{id}/approve|reject`, `GET /api/v1/alerts`, `GET /api/v1/audit-events`, `POST /api/v1/agent/sessions`, `POST /api/v1/agent/sessions/{id}/messages`, `GET /api/v1/integrations/health`.

Request bodies over 64 KiB are refused with `413 PAYLOAD_TOO_LARGE` (problem+json) before routing and authentication (spec 7a, review R7S-03). There is no time-window rate limit; agent runs are capped per process and per user (KNOWN_LIMITATIONS).
