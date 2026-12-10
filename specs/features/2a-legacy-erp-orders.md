# Feature 2a — Legacy ERP (SOAP) integration and orders-mcp

Status: **Locally verified, Independently reviewed** (2026-12-10; see `docs/reviews/phase-2a-review.md`). Phase 2, slice a. Related: ADR-0007, `specs/MCP_CONTRACTS.md` (orders-mcp), `docs/research/promostandards.md`.

## 1. Problem statement
Order status and purchase-order details live in a legacy ERP. The ERP's only interface is a SOAP 1.1 web service backed by a legacy schema that the application team does not own. Sales and support staff (and the agent) need answers to questions like "Where is PO-10245?" and "Which orders are late?". They must not need to know ERP codes, and must never receive raw SQL or XML access.

## 2. Business context
Suppliers in this industry commonly expose order status through SOAP services with numeric status codes, in-band error messages, and credentials in the message body. The public PromoStandards Order Status 1.0.0 WSDL has exactly this shape ([V], see research). Our fictional ERP borrows that shape but uses its own namespace and is **not** PromoStandards-compatible.

## 3. Functional requirements
| ID | Requirement |
|---|---|
| FR-2a-1 | A runnable SOAP 1.1 document/literal service ("legacy-erp") with a published WSDL and three operations: `GetOrderStatus`, `GetPurchaseOrder`, `GetOpenOrders` (paginated) |
| FR-2a-2 | The simulator reads a separate legacy database with legacy conventions: blank-padded `CHAR` keys, `CHAR(8)` dates with `00000000` meaning "none", `CHAR(14)` local timestamps, numeric status codes, upper-case names, PO numbers stored without the `PO-` prefix |
| FR-2a-3 | An application adapter calls the service with a real SOAP client (zeep, async) and translates ERP data into typed domain objects |
| FR-2a-4 | orders-mcp exposes `get_order_status`, `get_purchase_order`, `list_delayed_orders` |
| FR-2a-5 | Delay detection is a deterministic domain rule computed in our code, not by the ERP and not by the LLM |
| FR-2a-6 | ERP free text (status names, explanations) is returned as untrusted data |

## 4. Non-functional requirements
- Hardened XML parsing on **both** sides: no DTDs, no entities, no network access, size limits.
- Responses are capped at 1 MiB (streamed) before zeep parses them. Pages with more rows than requested are rejected. ERP money must be finite, non-negative and bounded.
- ERP call budget: 3 s per attempt. Up to 2 retries for idempotent reads, on connection errors and HTTP 502/503/504 only, with exponential backoff and full jitter. Never retry SOAP faults or in-band errors.
- The WSDL is loaded from a version-controlled local copy (`contracts/legacy-erp/LegacyErpOrderService.wsdl`). The endpoint address comes from configuration, so the application never fetches a WSDL from the network at runtime.
- All read operations are idempotent. No write operations exist in 2a. `SubmitPurchaseOrder` arrives with approvals in Phase 4.

## 5. Inputs and outputs (MCP tools)
| Tool | Input | Output (summary) |
|---|---|---|
| `get_order_status` | `purchase_order_number` `^PO-[0-9]{4,10}$` | PO number; factory orders (code, ERP status text [untrusted], lifecycle category, expected ship/delivery dates, ERP explanation [untrusted], `status_as_of`, per-order `is_delayed`, `delay_reasons`, `days_late`); top-level `is_delayed`; `as_of_business_date`, `source_system`, `retrieved_at` |
| `get_purchase_order` | same | Header (customer number and name, order date, in-hands date, currency), lines (line no., ERP item number, description, qty ordered/shipped, unit price, extended price), order total. Money is `Decimal`, serialized as strings |
| `list_delayed_orders` | `limit` 1–100 (default 25) | `as_of_business_date`, delayed orders (PO, factory order, status, dates, `days_late`, reasons), `truncated`, `orders_scanned` |

## 6. Contracts
- **SOAP:** namespace `urn:promoops:legacy-erp:orders:v1`. `soapAction` equals the operation name. Requests carry `wsVersion`, `id`, `password`. Application errors are returned **in-band** as `ErrorMessage{code, description}` (codes: `100` not found, `105` authentication failed, `110` invalid request value). Protocol errors (malformed XML, schema violation, DTD present) return a SOAP `Client` fault with HTTP 500. Unexpected server errors return a SOAP `Server` fault with HTTP 500.
- **Mapping (adapter):**
  - `PO-10245` ↔ ERP `10245`.
  - `validTimestamp` has no timezone and is ERP-local time (`America/New_York`). The adapter attaches the zone and converts to UTC.
  - Nil dates become `None`.
  - Unknown status codes map to lifecycle `UNKNOWN`. This is reported, never a crash.

## 7. Authorization
- orders-mcp is an OAuth resource server (same model as inventory-mcp): resource `http://localhost:8102/mcp`, server-wide and per-tool scope `orders:read`.
- ERP credentials are a **service** credential held by orders-mcp (`PROMOOPS_ERP_PASSWORD`). They are never derived from or exposed to the caller. The caller's token is never forwarded to the ERP (no passthrough).
- **Customer scoping is deferred to Phase 4:** `orders:read` currently sees all customers' orders. Customer assignments and ownership predicates arrive with the CRM/customer model. This is recorded in KNOWN_LIMITATIONS and tested from Phase 4.

## 8. Data model changes
- **App DB:** none (orders-mcp audits into the existing `tool_invocations`).
- **New legacy DB** (simulator-owned, separate Postgres instance `erp-db`): `ORDHDR`, `ORDLIN`, `ORDSTH` (status history), `CUSMST`; DDL in `database/legacy-schema/001_legacy_erp.sql`. The application never connects to it, and a test enforces that no application module references it.

## 9. Failure scenarios
| Scenario | Simulator trigger (simulation only) | Expected adapter → tool behaviour |
|---|---|---|
| ERP down / connection refused | service stopped / wrong port | retries, then `ERP_UNAVAILABLE` |
| Timeout | PO `99901`: sleeps 8 s | per-attempt timeout, retries, then `ERP_TIMEOUT` |
| Malformed XML response | PO `99902` | `ERP_BAD_RESPONSE`, no retry |
| SOAP Server fault | PO `99903` | `ERP_ERROR`, no retry |
| Response containing a DTD/XXE | PO `99904` | parse refused → `ERP_BAD_RESPONSE`; file content never read |
| HTTP 503 | PO `99905`: always 503 | retries, then `ERP_UNAVAILABLE` |
| Transient 503 | PO `99906`: alternates 503/OK | succeeds after one retry |
| Not found | unknown PO | in-band `100` → `ORDER_NOT_FOUND` |
| Wrong ERP credentials | misconfiguration | in-band `105` → `ERP_ERROR` (logged as config error; caller sees no detail) |

## 10. Security considerations
- XXE and billion-laughs requests to the simulator are rejected before parsing entities. Adapter responses containing a DTD are rejected (zeep `forbid_dtd`, `forbid_entities`, `forbid_external`).
- Tool inputs are pattern-bound. No free-form query reaches the ERP.
- ERP explanations can contain injection text (seeded on PO-10250) and are returned as untrusted fields.
- ERP credentials stay in `SecretStr` and never appear in logs, errors or tool output.

## 11. Acceptance criteria
| ID | Criterion |
|---|---|
| AC2a-01 | Real HTTP SOAP requests reach the simulator; the WSDL is served and is valid for zeep |
| AC2a-02 | The adapter maps legacy values correctly (prefix, nil dates, local timestamps → UTC, unknown codes) |
| AC2a-03 | `get_order_status`, `get_purchase_order` and `list_delayed_orders` return correct data via a real MCP client |
| AC2a-04 | Delay rule unit-tested at boundaries (due today is not late, terminal statuses are never late) |
| AC2a-05 | Each failure scenario in §9 yields the stated error code; retries happen only where specified (asserted by request counts) |
| AC2a-06 | XXE / DTD payloads are rejected on both sides |
| AC2a-07 | 401 / 403 / wrong-audience behaviour identical to inventory-mcp; an inventory-only token cannot call orders-mcp |
| AC2a-08 | `make up && make seed && make demo` shows the orders scenarios against real containers, with Keycloak tokens |

## 12. Testing strategy
- **Unit:** domain mapping and delay rule, retry policy with a fake clock, simulator XML hardening.
- **Integration:** simulator against real Postgres (Testcontainers), adapter against the real simulator over HTTP (uvicorn on loopback).
- **Contract:** orders-mcp over Streamable HTTP with real Postgres and the real simulator.
- **E2E:** Keycloak tokens against the compose stack.

## 13. Operational considerations
- Health: orders-mcp `/health/ready` checks the app DB only. ERP availability is reported per call, not as readiness: a down ERP must not take orders-mcp out of the load balancer for cached or other tools later.
- Logs carry the correlation ID, ERP operation, attempt number, latency and outcome. SOAP bodies are not logged.
- Runbook "ERP unavailable" is written in Phase 7. The error codes above are its entry points.

## 14. Trade-offs
- A hand-written SOAP simulator instead of spyne: spyne is unmaintained (last release 2022, Python ≤ 3.10). See ADR-0007.
- No circuit breaker yet. Bounded retries plus timeouts cap the damage. A breaker becomes worthwhile when the agent fans out many ERP calls per turn (Phase 3).
- `list_delayed_orders` scans open orders through pagination, capped at 20 pages. It sets `truncated=true` rather than scanning unboundedly.
