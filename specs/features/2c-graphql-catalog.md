# Feature 2c — Product catalog (GraphQL) and catalog-mcp

Status: **Locally verified, Independently reviewed** (2026-12-10; see `docs/reviews/phase-2c-review.md`). Phase 2, slice c. Related: specs 2a/2b (integration patterns), ADR-0007.

## 1. Problem statement
The primary scenario starts with "customized blue water bottles": the agent must find matching products and their variants, know which decoration methods apply and what they cost, and price a quantity deterministically. Product content and price lists live in a separate catalog service that exposes **GraphQL**.

## 2. Business context [I]
Promotional products are priced by **quantity breaks** (e.g. 100/250/500/1,000/2,500/5,000). Decoration adds a **setup charge** per colour per location (one-off) and a **run charge** per unit per colour per location, and each method has its own **production time**. Where a method can be applied is defined **per product** (no wrap print on a backpack). All catalog data here is fictional.

## 3. Functional requirements
| ID | Requirement |
|---|---|
| FR-2c-1 | A runnable GraphQL catalog simulator (Strawberry, own workspace package) with products, variants, price tiers and decoration methods. Depth, alias and token limits are enforced server-side |
| FR-2c-2 | An adapter sends **fixed, version-controlled GraphQL documents** with typed variables. The model never supplies GraphQL text, and no generic "query" tool exists |
| FR-2c-3 | Responses with a top-level `errors` array, including partial data, are treated as failures. Responses are validated with Pydantic and size-capped |
| FR-2c-4 | catalog-mcp exposes `search_products`, `get_product_details`, `get_decoration_options`, `price_product` |
| FR-2c-5 | `price_product` computes a deterministic Decimal breakdown in **our** domain: tier unit price × qty + setup (per colour × location) + run charges (per unit × colour × location), with half-up rounding per line. It is a price breakdown, **not** a binding quote. Persisted quotes with expiry belong to Phase 3 |

## 4. Non-functional requirements
- Same resilience policy as 2b: 2 s per attempt, 2 retries on connection/502–504, no retry on GraphQL errors.
- `search_products` text input: ≤ 64 characters, letters, digits, spaces and `-`, only. It is passed as a GraphQL **variable**, never interpolated.

## 5. Tool contracts
| Tool | Input | Output (summary) |
|---|---|---|
| `search_products` | `text` (optional), `category` (enum), `color` (optional, ≤ 32), `limit` 1–25 | product code, name, category, matching variant SKUs and colours, minimum quantity, "price from" |
| `get_product_details` | `product_code` (`^[A-Z]{2,5}-[0-9]{3}$`) | description [untrusted], variants, price tiers, available decoration method codes, imprint areas |
| `get_decoration_options` | `product_code` | per method: code, name, locations, max colours, setup charge per colour, run charge per unit, production business days |
| `price_product` | `sku`, `quantity` (≥ product minimum, ≤ 100,000), `decoration_method_code`, `imprint_colors` (1–12), `locations` (1–4) | tier applied, unit price, product subtotal, setup total, run-charge total, decorated unit price, grand total, currency, production business days, pricing source and version, `is_binding: false` |

**Errors:** `PRODUCT_NOT_FOUND`, `SKU_NOT_FOUND`, `DECORATION_NOT_AVAILABLE`, `QUANTITY_BELOW_MINIMUM`, `CATALOG_UNAVAILABLE`, `CATALOG_TIMEOUT`, `CATALOG_BAD_RESPONSE`, `CATALOG_ERROR`, `INVALID_ARGUMENT`, `FORBIDDEN`, `TIMEOUT`, `INTERNAL_ERROR`.

## 6. Authorization
- catalog-mcp: resource `http://localhost:8104/mcp`, scope `catalog:read`, exclusive audience.
- Catalog service credential: bearer API key, held as a `SecretStr`.

## 7. Data model changes
None in the app DB. Catalog data lives in the simulator. SKUs match the inventory seed (e.g. `WB-100-BLUE`), so tools can be chained.

## 8. Failure scenarios
- Search text `__fail500` → HTTP 500 → `CATALOG_ERROR`.
- `__fail503` → retried, then `CATALOG_UNAVAILABLE`.
- `__slow` → `CATALOG_TIMEOUT`.
- `__partial` → a response carrying `errors` → `CATALOG_BAD_RESPONSE`. The simulator returns `data: null` here, because the field is non-null; true partial data with errors is covered by an adapter unit test.
- `__badtype` → a price that is not a decimal → `CATALOG_BAD_RESPONSE`.

These triggers exist only in the simulator.

## 9. Security considerations
- No GraphQL injection surface: the documents are constants and the inputs are variables validated by pattern.
- Server-side: max 10 aliases and max 2,000 tokens; introspection disabled unless `CATALOG_SIM_INTROSPECTION=1`. A depth limiter (6) is configured for future schema growth, but today's schema is at most 2 levels deep, so depth is bounded by the schema shape. Strawberry's depth limiter does not count `__`-prefixed (introspection) fields, which is one more reason introspection stays off (review R2c-07).
- Untrusted catalog data is validated in JSON strict mode: no lax coercions, money only as plain decimal strings, canonicalised, constrained charsets for names and labels, and unique SKUs and decoration codes.
- Product descriptions are untrusted, and one carries an injection payload.

## 10. Acceptance criteria
| ID | Criterion |
|---|---|
| AC2c-01 | Real GraphQL requests reach the simulator. A depth or alias bomb sent directly to the simulator is rejected |
| AC2c-02 | Pricing unit tests: tier boundaries, setup per colour × location, run charges, rounding, minimum quantity |
| AC2c-03 | Partial-error and type-mismatch responses yield `CATALOG_BAD_RESPONSE` |
| AC2c-04 | The 4 tools work via a real MCP client. Tokens for other servers are rejected |
| AC2c-05 | Compose, Keycloak, demo and E2E are updated |

## 11. Trade-offs
- Pricing logic lives in our domain, not in the catalog: we fetch the price list, and our deterministic code does the arithmetic. This keeps one implementation shared by the API, the MCP server and the Phase 3 quote engine.
- No caching yet. Redis caching of catalog reads, with freshness metadata, arrives in Phase 5.
