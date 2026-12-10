# Feature 2b — Carrier integration (REST) and logistics-mcp

Status: **Locally verified, Independently reviewed** (2026-12-10; see `docs/reviews/phase-2b-review.md`). Phase 2, slice b. Related: spec 2a (same integration patterns), ADR-0007 (contract-first simulators).

## 1. Problem statement
The primary scenario ("2,000 bottles to Miami in 10 business days?") needs shipping cost and transit time, and support staff need shipment tracking. These live at a parcel/LTL carrier reached over a REST API. That API is rate limited, occasionally unavailable, and not always well behaved.

## 2. Business context
Suppliers quote freight per shipment from the shipping warehouse's postal code to the destination, by service level, and promise in-hands dates in **business days** [I]. The carrier here is entirely fictional ("Parcelzen Freight").

## 3. Functional requirements
| ID | Requirement |
|---|---|
| FR-2b-1 | A runnable REST carrier simulator (separate workspace package, API-key auth) with: rate quotes, shipment tracking with events, and a list of shipments in exception |
| FR-2b-2 | Deterministic pricing and transit times from published (fictional) zone tables. Amounts are decimal strings with ISO currency |
| FR-2b-3 | An adapter using HTTPX validates every response with Pydantic and translates it into domain records |
| FR-2b-4 | logistics-mcp exposes `calculate_shipping_cost`, `estimate_delivery_date`, `track_shipment`, `list_shipment_exceptions` |
| FR-2b-5 | Delivery dates are computed in **our** domain from the carrier's transit business days and our business calendar (weekends + configured holidays), not trusted from the carrier or the LLM |
| FR-2b-6 | The origin postal code comes from our warehouse master data (new `warehouses.postal_code`), never from tool arguments, so the model cannot price from an arbitrary origin |

## 4. Non-functional requirements
- Timeouts: 2 s per attempt. Retries: up to 2 for idempotent reads, on connection errors, 502/503/504 and **429**. A 429 honours `Retry-After` up to a 2 s cap; above the cap we fail fast with `CARRIER_RATE_LIMITED` instead of stalling the agent.
- Never retry 4xx other than 429. Never retry schema-invalid responses.
- The carrier API key is a service credential (`SecretStr`). It is never logged, and the caller's token is never forwarded.

## 5. Tool contracts
| Tool | Input | Output (summary) |
|---|---|---|
| `calculate_shipping_cost` | `origin_warehouse_code` (`^[A-Z]{3}-[0-9]{2}$`), `destination_postal_code` (`^[0-9]{5}$`), `total_weight_lb` (Decimal 0.1–20,000), `package_count` (1–500), `ship_date` (optional, today..today+60) | Quotes per service level: amount (Decimal), currency, transit business days, estimated delivery date (our calendar), quote expiry; `source_system`, `retrieved_at` |
| `estimate_delivery_date` | same origin/destination, `service_level` (`GROUND`/`TWO_DAY`/`OVERNIGHT`), `ship_date` (optional) | ship date, transit business days, estimated delivery date, calendar assumptions |
| `track_shipment` | `tracking_number` (`^PZ[0-9]{10}$`) | status, last event, events (time UTC, untrusted location and description), promised delivery date, `is_late`, `days_late` (calendar days; delivered shipments are never late) |
| `list_shipment_exceptions` | `limit` 1–100 | shipments in exception status with reason codes |

**Errors:** `SHIPMENT_NOT_FOUND`, `UNKNOWN_WAREHOUSE`, `UNSERVICEABLE_DESTINATION`, `CARRIER_RATE_LIMITED`, `CARRIER_UNAVAILABLE`, `CARRIER_TIMEOUT`, `CARRIER_BAD_RESPONSE`, `CARRIER_ERROR`, `INVALID_ARGUMENT`, `FORBIDDEN`, `TIMEOUT`, `INTERNAL_ERROR`. Carrier failures are audited as `upstream_error`.

## 6. Carrier API (simulator contract, OpenAPI published at `/openapi.json`)
- `POST /v1/rates`: body `{origin_postal_code, destination_postal_code, total_weight_lb, package_count, ship_date}` → `{quotes: [{service_level, amount, currency, transit_business_days, expires_at}]}`.
- `GET /v1/shipments/{tracking_number}` → `{tracking_number, status, promised_delivery_date, events: [...]}`.
- `GET /v1/transit-times?origin_postal_code=&destination_postal_code=` → `{transit_times: [{service_level, transit_business_days}]}` (used by `estimate_delivery_date`; no weight needed).
- `GET /v1/shipments?status=EXCEPTION&limit=` → `{shipments: [...]}`.
- Auth: `X-Api-Key` header. A wrong or missing key returns 401.
- Simulator rate limit: one global token bucket (default 20 req/s, burst 40) → 429 with `Retry-After`.
- Adapter: a 429 **without** a usable delta-seconds `Retry-After` fails fast with `CARRIER_RATE_LIMITED`. Responses must be uncompressed (`Accept-Encoding: identity`); compressed bodies are refused, because they would defeat the size cap.

## 7. Authorization
- logistics-mcp: resource `http://localhost:8103/mcp`, scope `logistics:read`, with the same layers as the other servers.
- Keycloak gets a `logistics:read` client scope with an audience mapper.

## 8. Data model changes
- Migration `0003`: `warehouses.postal_code CHAR(5) NOT NULL` with a format check, backfilled for the seed warehouses.
- Business calendar: holidays from configuration (`PROMOOPS_BUSINESS_HOLIDAYS`, ISO dates). No table yet.

## 9. Failure scenarios (simulator triggers)
| Scenario | Trigger | Expected |
|---|---|---|
| Rate limited, short `Retry-After` | destination `00429` | 1 retry after waiting, then success |
| Rate limited, long `Retry-After` (30 s) | destination `00430` | no wait, `CARRIER_RATE_LIMITED` |
| 500 | destination `00500` | `CARRIER_ERROR`, no retry |
| 503 | destination `00503` | 2 retries, then `CARRIER_UNAVAILABLE` |
| Timeout | destination `00408` (sleeps 5 s) | retries, then `CARRIER_TIMEOUT` |
| Invalid payload | destination `00422`: amount is not a number | `CARRIER_BAD_RESPONSE`, no retry |
| Unserviceable | destination `99999` | carrier 422 → `UNSERVICEABLE_DESTINATION` |
| Unknown tracking | any unseeded number | 404 → `SHIPMENT_NOT_FOUND` |

## 10. Security considerations
- No URL, host or path arguments: the endpoint is fixed by configuration (no SSRF surface).
- Event descriptions are untrusted text. One seeded shipment carries an injection payload.
- The API key stays out of logs and errors; a test asserts this.

## 11. Acceptance criteria
| ID | Criterion |
|---|---|
| AC2b-01 | Real HTTP requests reach the carrier simulator; the adapter validates responses |
| AC2b-02 | Business-day arithmetic is unit-tested: weekends, holidays, Friday ship date, zero-day transit |
| AC2b-03 | Every §9 scenario yields the stated code, with request counts asserted |
| AC2b-04 | The 4 tools work through a real MCP client; tokens for other servers are rejected |
| AC2b-05 | Compose, demo and E2E updated; `make demo` shows a Miami freight quote with an estimated delivery date |

## 12. Testing strategy
Unit (calendar, retry/429 policy, mapping) → integration (adapter vs. the real simulator over HTTP) → contract (logistics-mcp) → E2E (Keycloak).

## 13. Operational considerations
Readiness covers our own DB only. Carrier latency and outcome are logged per call. Quote expiry is surfaced so the agent doesn't reuse stale quotes.

## 14. Trade-offs
Freight is quoted per shipment and not split per warehouse automatically: the caller passes the origin. The quotation workflow (Phase 3) combines the allocation plan with per-origin quotes. There is no circuit breaker yet; the 429 cap bounds the worst-case latency.
