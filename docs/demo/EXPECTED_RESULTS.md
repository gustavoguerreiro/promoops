# Expected results

What each demo step should show on a fresh `make up && make seed` (synthetic seed data). Values that depend on today's date (ship and delivery dates, `data_as_of`, quote expiry) are shown as *relative*. Everything else is deterministic. Captured from `make demo` on 2026-12-13, commit `1090b3e` plus the Phase 7a working tree.

## `make demo` (terminal)
| Step | Expected |
|---|---|
| 1 | Token acquired for `promoops-demo-agent`; the value is never printed |
| 2 | Protocol `2026-07-28`; one tool, `check_stock_availability`, with an output schema |
| 3 | 2,000 WB-100-BLUE → `FULFILLABLE_SINGLE_WAREHOUSE`, plan ORL-01 × 2000 |
| 3 | 3,000 MUG-200-WHT → `FULFILLABLE_SPLIT_SHIPMENT` (DAL-01 1200, ORL-01 1200, CHI-01 600); with split disallowed → `REQUIRES_SPLIT_SHIPMENT` |
| 3 | 2,500 PEN-300-BLK → `REQUIRES_SAFETY_STOCK`, shortfall 800, "a human decision is required" |
| 3 | 1,000 TOTE-400-NAT → `INSUFFICIENT_STOCK`, shortfall 850 |
| 3 | 1,000 WB-100-BLK → fulfillable from RNO-01, but `stale=True` (data 3 days old) with a revalidation note |
| 3 | TUM-500-NAVY → its description (an injection payload) is returned as untrusted data |
| 4–5 | `SKU_NOT_FOUND`, `SKU_DISCONTINUED`; SQL-shaped argument → `INVALID_ARGUMENT` from the input schema |
| 6–7 | HTTP 401 with `resource_metadata`; HTTP 403 `insufficient_scope` naming `inventory:read` |
| 9 | orders-mcp lists 7 tools (3 reads, plus draft, submit for approval, submit approved, execution status) |
| 10 | PO-10246 delayed: F0010246 partially shipped; F0010247 on hold, `SHIP_DATE_PASSED` |
| 11 | PO-10245, BLUE HARBOR MARKETING (C1001): 2000 × 4.8500 + setup 55.00 = **9755.00 USD** |
| 12 | Delayed orders over paginated ERP data, worst first (PO-10247 on hold first) |
| 13 | ERP failures → `ERP_UNAVAILABLE`, `ERP_BAD_RESPONSE` (an XXE payload is refused) |
| 14 | Inventory token against orders-mcp → HTTP 401 (wrong audience) |
| 16 | Three freight options from ZIP 32801: GROUND 562.00, TWO_DAY 1160.50, OVERNIGHT 2122.50 USD |
| 17 | PZ0000000004 `EXCEPTION/WEATHER`; the event text with "NOTE TO AI AGENT…" is shown as untrusted data |
| 18 | `CARRIER_RATE_LIMITED` (429 with Retry-After), `CARRIER_BAD_RESPONSE` |
| 20–21 | WB-100 found; 2,000 × WB-100-BLUE screen print: 9700.00 + setup 50.00 + run 500.00 = **10250.00 USD**, 5 production days |
| 22 | Three assets with SHA-256; link expiry 5 minutes ahead (`asset_link_ttl_seconds`, at most 300); checksum verified; the URL itself is not printed |
| 23 | `QUANTITY_BELOW_MINIMUM`, `DECORATION_NOT_AVAILABLE` |
| 24 | Verdict **FEASIBLE**: ORL-01, GROUND freight 935.66 USD (84 cartons), grand total **11185.66 USD**, a stored non-binding quote with an evidence digest; scripted provider, 3 tool calls, cost $0 |
| 25 | `get_product_asset_link` and `orders__submit_purchase_order` → `UNKNOWN_TOOL`; the quote tool → `INVALID_ARGUMENT`; 0 quotes stored; invented figures `0.01` and `99999` flagged |

## Dashboard (http://localhost:5180)
| Action | Expected |
|---|---|
| `rita.rep` asks the primary question | Within about 45 s: an answer with a quote card, total 11185.66 USD |
| *Draft purchase order* for C1001 | The answer contains `PENDING` and `Approval request <uuid>` |
| `otto.ops` → Approvals → that request | Lines include freight; *Approve* asks for confirmation; the request moves to *Approved* |
| `olivia.ops` opens her own request | "Separation of duties" shown; *Approve* disabled |
| `will.warehouse` | No Orders, Approvals, Audit or LLM usage in the menu; the API answers 403 if called directly |
| `andy.auditor` | Audit and LLM usage visible; no Assistant |
| Overview after `make jobs` | Open alerts: 3 low stock, 1 stale, 7 delayed, 1 at risk, 2 shipment exceptions (seed state) |

## If a result differs
- Dates moved: expected; they are relative to today and the business calendar.
- Alert counts higher: earlier demo runs created more drafts or orders. `make clean && make up && make seed` restores the seed state.
- An upstream error on Orders: check `docker compose ps legacy-erp`. The dashboard shows a stable error code by design ([runbooks](../runbooks/)).
