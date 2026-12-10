# MCP Contracts

Status:
- `check_stock_availability` is **Specified → Implemented in Phase 1**.
- All other tools are **Planned**. Their contracts will be finalized in feature specs before implementation.

Protocol target: MCP **2026-07-28** via SDK `mcp==2.3.0`. Clients on 2025-era revisions are served by the SDK's legacy path; see [`../docs/mcp/compatibility-policy.md`](../docs/mcp/compatibility-policy.md).

## Conventions (all servers)

| Concern | Rule |
|---|---|
| Transport | Streamable HTTP at `/mcp`. `json_response=True` (no server-initiated messages are needed). `stateless_http=True` |
| Auth | OAuth 2.1 resource server. RFC 9728 metadata at `/.well-known/oauth-protected-resource/mcp`. Bearer JWT required on every request |
| Audience | Each server has a distinct resource URI. The token's `aud` must contain it |
| Server-wide scope | Enforced by the SDK (`AuthSettings.required_scopes`) → HTTP 403 `insufficient_scope` |
| Per-tool scope | Enforced inside the tool via `require_scopes(...)` → tool error `FORBIDDEN` |
| Host/Origin | DNS-rebinding protection always on, with explicit allow-lists from configuration |
| Inputs | Pydantic-validated. Strings have patterns and max lengths, numbers have bounds, lists have max sizes |
| Outputs | Pydantic model, so the SDK publishes an `outputSchema` and returns `structuredContent`, plus a short text summary |
| Errors | Domain errors raise `ToolError("<CODE>: <message>")` → `isError: true`. Codes are stable and documented per tool. Internal exceptions are logged with the correlation ID and returned as `INTERNAL_ERROR` with no stack trace or SQL |
| Audit | Every invocation that **reaches the tool body** writes a `tool_invocations` row: tool, subject, client_id, outcome, error code, latency, sanitized arguments. Requests rejected earlier are only in the structured access log, not in the durable audit (known gap, planned for Phase 4 `audit_events`; review M-1/F-08). Those are transport 401/403 responses and SDK schema-validation failures |
| Forbidden tool shapes | No SQL, shell, URL, filesystem-path or "query anything" parameters |

## inventory-mcp

Resource URI (local default): `http://localhost:8101/mcp`. Server-wide scope: `inventory:read`.

### `check_stock_availability` — Phase 1

**Purpose.** Can a given quantity of one SKU be supplied from current stock? From which warehouse(s)? How fresh is the data? Read-only.

**Input**

| Field | Type | Rules |
|---|---|---|
| `sku` | string | Pattern `^[A-Z0-9]{2,12}(-[A-Z0-9]{1,12}){0,4}$`, max 64. Must already be upper case; there is no silent normalization |
| `quantity` | integer | 1 ≤ q ≤ 1,000,000 |
| `warehouse_codes` | string[] \| null | Optional filter. ≤ 10 items, each `^[A-Z]{3}-\d{2}$`, unique |
| `allow_split_shipment` | boolean | Default `true` |

**Output** (`StockAvailabilityResult`)

| Field | Type | Meaning |
|---|---|---|
| `sku`, `product_name`, `variant_description` | string | |
| `product_description` | string | **Untrusted** catalog free text, returned as data. Seed data includes a prompt-injection payload here on purpose |
| `requested_quantity` | int | |
| `status` | enum | `FULFILLABLE_SINGLE_WAREHOUSE`, `FULFILLABLE_SPLIT_SHIPMENT`, `REQUIRES_SPLIT_SHIPMENT`, `REQUIRES_SAFETY_STOCK`, `INSUFFICIENT_STOCK` |
| `can_fulfill` | bool | True only for the two `FULFILLABLE_*` statuses |
| `total_available_to_promise` | int | Σ max(0, on_hand − reserved) over considered warehouses |
| `total_allocatable` | int | Σ max(0, ATP − safety_stock) |
| `shortfall` | int | max(0, requested − total_allocatable) |
| `allocation_plan` | list of `{warehouse_code, quantity}` | Empty unless fulfillable |
| `warehouses` | list | Per warehouse: code, name, city, state, on_hand, reserved, available_to_promise, safety_stock, allocatable, below_safety_stock, last_updated_at, is_stale |
| `data_as_of` | datetime (UTC) \| null | Oldest `last_updated_at` among considered warehouses; null when no warehouse holds a record |
| `stale_data` | bool | Any considered warehouse older than the staleness threshold |
| `source_system` | string | `promoops-inventory-db` |
| `notes` | string[] | Deterministic human-readable caveats |

**Allocation rules** (implemented in `promoops.inventory.domain`):
1. Consider active warehouses, after the optional filter.
2. If one warehouse's `allocatable ≥ quantity`, choose the warehouse with the largest `allocatable` (ties broken by code). Status `FULFILLABLE_SINGLE_WAREHOUSE`.
3. Else, if `allow_split_shipment` and Σ allocatable ≥ quantity, allocate greedily by descending allocatable (ties broken by code). Status `FULFILLABLE_SPLIT_SHIPMENT`.
4. Else, if Σ allocatable ≥ quantity but split shipment is disallowed: `REQUIRES_SPLIT_SHIPMENT`, with no plan.
5. Else, if Σ ATP ≥ quantity, which is only possible by consuming safety stock: `REQUIRES_SAFETY_STOCK`, with no plan.
6. Else `INSUFFICIENT_STOCK`.

Statuses 4 and 5 are never `can_fulfill`. A human must decide.

**Errors**

| Code | When |
|---|---|
| `SKU_NOT_FOUND` | No variant with that SKU |
| `SKU_DISCONTINUED` | Variant exists but is inactive |
| `UNKNOWN_WAREHOUSE` | The filter contains a code that does not exist or is inactive |
| `INVALID_ARGUMENT` | Passed the SDK schema check but failed the tool's own validation (e.g. duplicate `warehouse_codes`: the SDK does not enforce `uniqueItems`) |
| `TIMEOUT` | The lookup exceeded the tool deadline (audited as `internal_error`) |
| `FORBIDDEN` | Token lacks `inventory:read` (defence in depth; the SDK rejects first) |
| `INTERNAL_ERROR` | Unexpected failure. Details are only in the logs |

Argument-schema violations are rejected by the SDK before the tool runs (`isError: true` with a Pydantic validation message and no code prefix; clients map it to `INVALID_ARGUMENT`). Note that the SDK **ignores unknown argument names** rather than rejecting them. This is harmless here because identity and approval never come from arguments (SEC-02).

**Side effects.** None on business data. One audit row per call.

**Timeout.** Statement timeout of 2 s on the DB session; tool-level deadline 5 s on the lookup; the audit write is bounded separately (2 s), and pool checkout fails after 5 s.

**Authorization.** `inventory:read`. Inventory is not customer-scoped, so no resource-ownership check is needed.

### Planned inventory tools

`get_inventory_levels`, `find_low_stock_products`, `get_inventory_movements`, `estimate_production_lead_time` (production lives in inventory-mcp until a separate boundary is justified; see ADR-0002).

## orders-mcp — Phase 2a (implemented)

Resource URI (local default): `http://localhost:8102/mcp`. Server-wide and per-tool scope: `orders:read`. Backed by the simulated legacy ERP over SOAP. The full contract is in [`features/2a-legacy-erp-orders.md`](features/2a-legacy-erp-orders.md).

| Tool | Input | Notes |
|---|---|---|
| `get_order_status` | `purchase_order_number` (`^PO-[0-9]{4,10}$`) | One entry per factory order: lifecycle, dates, delay flags vs. business date (America/New_York), `status_as_of` (UTC). ERP status text and explanations are untrusted |
| `get_purchase_order` | same | Lines with Decimal unit and extended prices (JSON strings); `order_total` |
| `list_delayed_orders` | `limit` 1–100, default 25 | Most overdue first; `orders_scanned`; `truncated` if the limit or the 20-page scan cap cut the list |

**Errors:** `ORDER_NOT_FOUND`, `ERP_UNAVAILABLE`, `ERP_TIMEOUT`, `ERP_BAD_RESPONSE`, `ERP_ERROR` (audited as `upstream_error`), plus `INVALID_ARGUMENT`, `FORBIDDEN`, `TIMEOUT` and `INTERNAL_ERROR`.

**Side effects:** none (read-only). One audit row per call that reaches the tool body.

**Not yet:** customer scoping. `orders:read` sees every customer's orders until Phase 4 introduces customer assignments.

## logistics-mcp: Phase 2b (implemented)

Resource URI (local default): `http://localhost:8103/mcp`. Scope: `logistics:read`. Backed by the simulated carrier REST API. The full contract is in [`features/2b-carrier-rest-logistics.md`](features/2b-carrier-rest-logistics.md).

| Tool | Input | Notes |
|---|---|---|
| `calculate_shipping_cost` | `origin_warehouse_code`, `destination_postal_code` (5-digit ZIP), `total_weight_lb` (Decimal, 1 decimal place, 0 < w ≤ 20,000), `package_count` (1–500), `ship_date` (optional, today..+60 days) | Origin ZIP resolved from warehouse master data. Quotes are cheapest first, with Decimal amounts and an estimated delivery date from our business calendar |
| `estimate_delivery_date` | origin, destination, `service_level`, optional `ship_date` | Non-business ship dates roll forward (noted in `assumptions`) |
| `track_shipment` | `tracking_number` (`^PZ[0-9]{10}$`) | `is_late` and `business_days_late` judged against our business date. Event descriptions are untrusted |
| `list_shipment_exceptions` | `limit` 1–100 | Shipments in EXCEPTION status |

**Errors:**
- Carrier failures, audited as `upstream_error`: `CARRIER_RATE_LIMITED`, `CARRIER_UNAVAILABLE`, `CARRIER_TIMEOUT`, `CARRIER_BAD_RESPONSE`, `CARRIER_ERROR`.
- Caller-facing, audited as `tool_error`: `UNKNOWN_WAREHOUSE`, `UNSERVICEABLE_DESTINATION`, `SHIPMENT_NOT_FOUND`, `INVALID_ARGUMENT`.
- Common: `FORBIDDEN`, `TIMEOUT`, `INTERNAL_ERROR`.

## catalog-mcp: Phase 2c (implemented)

Resource URI (local default): `http://localhost:8104/mcp`. Scope: `catalog:read`. Backed by the simulated GraphQL catalog. Only **fixed GraphQL documents** with typed variables are sent; there is no generic query tool. The full contract is in [`features/2c-graphql-catalog.md`](features/2c-graphql-catalog.md).

| Tool | Input | Notes |
|---|---|---|
| `search_products` | `text` (`^[A-Za-z0-9 -]{1,64}$`), `category` (enum), `color`, `limit` 1–25 | Active matching variants and the lowest tier price |
| `get_product_details` | `product_code` (`^[A-Z]{2,5}-[0-9]{3}$`) | The description is untrusted. `shipping` (Phase 3, additive): `units_per_carton`, `carton_weight_lb` (Decimal string, one decimal) |
| `get_decoration_options` | `product_code` | Setup and run charges, max colours, production business days |
| `price_product` | `sku`, `quantity` 1–100,000, `decoration_method_code`, `imprint_colors` 1–12, `locations` 1–4 | Deterministic Decimal breakdown computed in our domain; `is_binding: false`; excludes freight |
| `list_product_assets` (2d) | `product_code` | Asset IDs, type, filename, size, SHA-256. Object keys are never exposed |
| `get_product_asset_link` (2d) | `asset_id` (lower-case UUID) | Presigned GET URL (≤ 300 s, forced `attachment` disposition and content type), issued after a HEAD check of size, ETag (MD5) and content type. Errors: `ASSET_NOT_FOUND` (tool_error); `ASSET_INTEGRITY_ERROR`, `STORAGE_UNAVAILABLE`, `STORAGE_ERROR` (upstream_error) |

**Errors:**
- Caller-facing, audited as `tool_error`: `PRODUCT_NOT_FOUND`, `SKU_NOT_FOUND`, `DECORATION_NOT_AVAILABLE`, `QUANTITY_BELOW_MINIMUM`, `INVALID_ARGUMENT`.
- Upstream, audited as `upstream_error`: `CATALOG_UNAVAILABLE`, `CATALOG_TIMEOUT`, `CATALOG_BAD_RESPONSE`, `CATALOG_ERROR`.
- Common: `FORBIDDEN`, `TIMEOUT`, `INTERNAL_ERROR`.

## Agent toolbox (Phase 3, client side)

The agent orchestrator (spec 3) is an MCP **client**, not a server. It discovers tools live and exposes them to the model as `<server>__<tool>`, only if they are on an allowlist:
- **Exposed:** all read tools above, except `get_product_asset_link`. A presigned URL is a bearer capability and must not reach model context or provider logs.
- **One local workflow tool,** `quoting__prepare_fulfillment_quote` (spec 3 §5). It takes inputs only (SKU, quantity, decoration, ZIP, deadline in business days) and calls `price_product`, `get_product_details`, `check_stock_availability` and `calculate_shipping_cost` itself.
- **Tokens:** one client-credentials token per server (`promoops-agent`, a single read scope each). Each request carries `x-correlation-id: <agent run id>`.

## Planned servers (Phase 2+)

| Server | Tools | Scopes |
|---|---|---|
| orders-mcp (Phase 4 additions) | `create_purchase_order_draft`, `submit_purchase_order_for_approval`, `submit_approved_purchase_order` | `orders:draft`, `orders:request_approval`, `orders:execute` |
| crm-mcp | `get_customer_profile`, `get_customer_order_history`, `create_support_ticket` | `crm:read`, `crm:tickets:create` |

Approval is **not** an MCP tool. `orders:approve` is never granted to agent identities, and approval happens only through the API with a human session (ADR-0005, planned).
