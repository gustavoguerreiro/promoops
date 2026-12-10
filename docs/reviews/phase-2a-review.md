# Phase 2a review: legacy ERP (SOAP), zeep adapter, orders-mcp

Date: 2026-12-10.

**How the review ran:**
- One **separate reviewer subagent**, starting from a fresh context with read-only instructions. It probed the local stack and used throwaway scripts in a scratch folder. It did not write this code.
- The main agent then verified every finding before fixing it. R2a-01 was reproduced first: the password appeared 3 times in DEBUG logs.
- Human review: not performed.

## Findings and resolution

| ID | Sev. | Finding | Verified | Resolution | Regression test |
|---|---|---|---|---|---|
| R2a-01 | Medium | zeep logs whole SOAP envelopes at DEBUG, including the ERP password. The redactor did not cover XML elements | **Reproduced** (3 occurrences) | `zeep` loggers pinned to WARNING; XML-element redaction added; the custom transport never logs envelopes | `test_erp_password_never_reaches_logs_even_at_debug`, `test_xml_password_elements_are_redacted` |
| R2a-02 | Medium | No response-size cap. zeep buffers the body and parses it synchronously on the event loop (a 13.7 MB response stalled the loop for 4.3 s) | Confirmed in code | `BoundedAsyncTransport` streams the response with a 1 MiB cap (Content-Length and accumulated bytes); pages with more rows than requested are rejected | `test_oversized_response_rejected_before_parsing[2]`, `test_page_with_more_rows_than_requested_is_rejected` |
| R2a-03 | Medium | A token requesting both scopes carries both MCP audiences and was accepted by both servers | Confirmed with real Keycloak (two-element `aud`) | MCP servers validate with `exclusive_audience=True`: `aud` must be exactly the server's own resource. ADR-0004 updated | `test_exclusive_audience_rejects_multi_resource_tokens`, `test_multi_audience_token_rejected`, E2E `test_token_with_both_scopes_rejected_by_both_servers` |
| R2a-04 | Low | `httpx.DecodingError` became `INTERNAL_ERROR`. NaN or negative ERP prices surfaced as the caller's `INVALID_ARGUMENT` | Confirmed | Decoding errors and any other zeep error map to `ERP_BAD_RESPONSE`. Money and quantities from the ERP must be finite, non-negative and bounded. The runner no longer maps every `ValidationError` to `INVALID_ARGUMENT`: only an explicit `InvalidArgumentError` from input validation does | `test_undecodable_body_is_bad_response`, `test_implausible_money_from_erp_is_bad_response[4]` |
| R2a-05 | Low | Every `httpx.TransportError` was retried, including configuration bugs | Confirmed | Retries only on connect, read, write and remote-protocol errors, timeouts and 502/503/504 | `test_http_status_retry_classification[5]`, `test_misconfigured_endpoint_is_not_retried` |
| R2a-06 | Low | The simulator raised a SOAP Server fault on non-ASCII credentials | Confirmed | Credentials compared as bytes | `test_non_ascii_credentials_get_inband_auth_error` |
| R2a-07 | Low | The simulator buffered the whole request before the size check | Confirmed in code | Content-Length check, then a capped stream | `test_oversized_request_refused_before_buffering` |
| R2a-08 | Low | `queryType=2` was unreachable because the XSD allowed only digits | Confirmed | Added a `ReferenceNumber` type (`[0-9]{4,10}\|F[0-9]{7,9}`) | `test_query_by_factory_order_number` |
| R2a-09 | Low | zeep's transport leaked a sync `httpx.Client` | Confirmed in zeep source | The adapter passes its own `wsdl_client` and closes it after WSDL load. zeep overwriting headers on the injected client is harmless here (we set none) and documented | — |
| R2a-10 | Low | orders-mcp and the API trusted `X-Forwarded-*` | Confirmed | `proxy_headers=False` on all entrypoints | — |
| R2a-11 | Low | Spec/code drift: top-level `delay_reasons`, `INVALID_ARGUMENT` missing from tool descriptions, ERP timezone tied to the business timezone | Confirmed | Spec clarified (reasons are per factory order); tool descriptions fixed; separate `erp_time_zone` setting | — |
| R2a-12 | Low | Test gaps: readiness tested with the ERP up; page cap untested; no 502/504/500 tests; structural DTD check masked by the regex | Confirmed | Each gap now has a test (see the tests listed above, plus `test_orders_mcp_stays_ready_when_erp_is_down`, `test_page_cap_bounds_fan_out_and_sets_truncated`, `test_dtd_in_utf16_is_rejected_structurally`) | — |

## Informational, accepted
- zeep can log raw ERP values on deserialization errors at ERROR level. These are business data, not credentials, and are now behind the zeep WARNING floor and the redactor.
- zeep does not enforce XSD facets such as `maxLength` on responses. ERP free text is labelled untrusted. Length bounds belong in Phase 3, where text is passed to the LLM.
- Loading the WSDL synchronously at startup (~0.15 s) is accepted.
- The simulator's flaky-503 counter (PO 99906) is per-process state, so its test assumes a fresh simulator per session.

## Post-fix verification (2026-12-10)
- `make lint`: clean. `make typecheck`: clean (44 files).
- `make test`: **239 passed** (coverage 84%).
- `make up`: all 7 services healthy.
- `make test-e2e`: **11 passed**.
- `make demo`: complete.
