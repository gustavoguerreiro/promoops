# Phase 2b review: carrier REST integration, logistics-mcp

Date: 2026-12-10.

**How the review ran:**
- One **separate reviewer subagent**, starting from a fresh context with read-only instructions. It probed the local stack and used scratch scripts. It did not write this code.
- The main agent verified each finding before fixing it. R2b-01 was reproduced first: a 65 KB gzip body was inflated before the cap was checked.
- Human review: not performed.

| ID | Sev. | Finding | Verified | Resolution | Regression test |
|---|---|---|---|---|---|
| R2b-01 | Medium | A compressed response gets around the size cap. httpx asks for gzip by default and `aiter_bytes()` inflates before the cap is checked. This affects **both** adapters and weakened the R2a-02 fix | **Reproduced** | Adapters send `Accept-Encoding: identity`; `read_capped` refuses any non-identity `Content-Encoding` and reads `aiter_raw()`, so the cap bounds real memory | `test_gzip_bomb_is_refused_without_inflating`; the ERP `test_undecodable_body_is_bad_response` now covers the refusal |
| R2b-02 | Low | A hostile `Retry-After` (`"9"*400`, `"²"`) crashed with `OverflowError`/`ValueError` → `INTERNAL_ERROR` | Confirmed | Strict `[0-9]{1,6}` pattern; anything else fails fast as `CARRIER_RATE_LIMITED` | `test_hostile_retry_after_fails_fast_instead_of_crashing[5]` |
| R2b-03 | Low | The simulator's body cap was bypassed by chunked uploads | Confirmed | Pure-ASGI `BodyLimit` reads up to the cap before the app runs, then replays the body. A first attempt that raised inside `receive` was itself wrong: FastAPI turned it into a 400. The test caught it | `test_simulator_caps_chunked_request_bodies` |
| R2b-04 | Low | A contract test failed on Sundays; `is_late` with `business_days_late=0` was contradictory | Confirmed | Lateness now uses **calendar** `days_late`, consistent with order delays | `test_track_shipment_with_untrusted_event_text` (`days_late == 2`) |
| R2b-05 | Low | The tracking number was interpolated into the URL path with no adapter-level check | Confirmed | `fullmatch(PZ\d{10})` in the adapter (defence in depth) | `test_tracking_number_cannot_steer_the_url[4]` |
| R2b-06 | Low | Responses were not checked against the request: shipment ID, exception status, quote currency and uniqueness | Confirmed | Mismatches are `CARRIER_BAD_RESPONSE` | `test_mismatched_shipment_is_bad_response`, `test_exception_list_with_wrong_status_is_bad_response`, `test_inconsistent_quotes_are_bad_response[2]` |
| R2b-07 | Low | Timestamps were not normalised to UTC | Confirmed | `.astimezone(UTC)` on events and quote expiry | covered by contract tests |
| R2b-08 | Low | `location` and `exception_reason` were untrusted but unlabelled | Confirmed | `location` labelled untrusted; `exception_reason` restricted to `^[A-Z_]{1,40}$` | `test_free_text_reason_code_rejected` |
| R2b-09 | Low | Test gaps: audit outcomes, ConnectError, readiness with carrier down, MCP-level carrier codes, holidays end to end, holiday env parsing, `Retry-After` on the last attempt, declared oversized length, header-style key redaction | Confirmed | All added | `test_audit_outcomes[3]`, `test_connect_error_is_retried_then_unavailable`, `test_ready_when_carrier_down_and_holidays_respected`, `test_carrier_failures_over_mcp[3]`, `test_business_holidays_parse_from_environment`, `test_short_retry_after_on_final_attempt_reports_rate_limited`, `test_declared_oversized_content_length_rejected`, `test_header_style_api_key_is_redacted` |
| R2b-10 | Low | Nothing tied upstream retry budgets to tool deadlines | Confirmed | `Settings` validator: worst case (attempts × timeout + waits) must stay below the tool timeout, for both ERP and carrier | `test_settings_reject_upstream_budget_exceeding_tool_timeout` |
| I-1 | Info | The holiday list was incomplete | Accepted | Compose lists the 2026–2027 US federal holidays; a holiday table is planned for Phase 5 | — |
| I-2 | Info | `1E+3` weights were sent in exponent notation | Fixed | `format(d, "f")` | `test_weight_is_sent_in_plain_decimal_notation` |
| I-3 | Info | Alembic double-prefixed the check-constraint name | Fixed for 0003 (`op.f`), verified in a fresh DB | 0001/0002 names are double-prefixed in existing DBs (pre-existing, harmless); tracked in KNOWN_LIMITATIONS | — |
| I-4 | Info | Spec drift (`/v1/transit-times`, global bucket, 429 without `Retry-After`) | Fixed in spec | — | — |
| I-5 | Info | `trust_env=True` on clients carrying credentials | Fixed | `trust_env=False` on default clients (carrier and ERP) | — |
| I-6 | Info | Delivered-late is not reported; New York "today" is used for all warehouses; roll-forward can exceed day 60 | Accepted and documented | — | — |
| I-7 | Info | The 00429 alternation is process-global | Accepted (same as the ERP 99906 trigger) | — | — |

## Post-fix verification (2026-12-10)
- `make lint` and `make typecheck`: clean (56 files).
- `make test`: **341 passed** (coverage 85%).
- `make clean && make up && make seed`: a fresh install with all 9 services healthy.
- `make test-e2e`: **13 passed**.
- `make demo`: complete.
