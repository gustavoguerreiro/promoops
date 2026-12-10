# Phase 2c review: GraphQL catalog, catalog-mcp

Date: 2026-12-10.

**How the review ran:**
- One **separate reviewer subagent**, starting from a fresh context with read-only instructions. It probed the simulator in-process and the live endpoints without credentials, and ran mutation tests. It did not write this code.
- The main agent verified the findings before fixing them. R2c-02 was reproduced: with HALF_EVEN rounding, all 15 pricing tests still passed.
- Human review: not performed.

The reviewer explicitly checked whether lessons from the 2a/2b reviews were applied. Four were not (R2c-05, R2c-06, R2c-08, R2c-09), and those gaps are fixed below.

| ID | Sev. | Finding | Verified | Resolution | Regression test |
|---|---|---|---|---|---|
| R2c-01 | Medium | Pricing accepted imprint locations a product does not have (e.g. 3 screen-print locations on a backpack with only a front panel) | Confirmed | The catalog defines decoration locations **per product**, and the domain bounds `locations` by that list | `test_locations_are_bounded_per_product`, contract `test_locations_bounded_by_product_not_method` |
| R2c-02 | Medium | The "rounding" test used no tie, so HALF_EVEN and DOWN mutants survived (AC2c-02 unmet) | **Reproduced** | Exact ties for subtotal, run charge and decorated unit price, with literal expected values. HALF_EVEN and DOWN mutants now fail 3 tests each | `test_product_subtotal_rounds_ties_half_up`, `test_run_charge_rounds_ties_half_up`, `test_decorated_unit_price_rounds_ties_half_up` |
| R2c-03 | Medium | README and RTM claimed 2c was "independently reviewed" **while the review was still running**; PROJECT_STATUS said 2c had not started | Confirmed | Docs were made consistent only after this file existed. Recorded as process defect D-15 | — |
| R2c-04 | Low | Untrusted catalog data was validated in lax mode (`true` → 1, `"100"` → 100, float money) | Confirmed | Strict models validated in **JSON mode** (verified empirically; Python-mode strictness differs); money accepted only as plain decimal strings | `test_strict_types_and_uniqueness[11]` |
| R2c-05 | Low | Duplicate SKUs and decoration codes were accepted (the R2b-06 lesson was not applied) | Confirmed | Rejected as `CATALOG_BAD_RESPONSE` | same |
| R2c-06 | Low | Non-canonical money echoed (`1E+5`, `6.950000`, `-0`) (repeat of 2b I-2) | Confirmed | A strict pattern rejects exponents, signs and excess decimals; values are canonicalised to 2 decimals unless 4 are needed | `test_money_is_canonicalised` |
| R2c-07 | Low | The depth limiter can never trigger (schema depth 2; introspection fields are not counted) | Confirmed | Spec corrected: depth is bounded by schema shape plus the token limit, and introspection stays off. The limiter is kept for future schema growth | existing alias/token/introspection tests |
| R2c-08 | Low | Search results were not checked against the request; products whose only colour match was inactive were listed | Confirmed | Category mismatch → `CATALOG_BAD_RESPONSE`; products without an active matching variant are dropped | `test_search_category_mismatch_is_bad_response`, `test_search_by_colour_words_and_inactive_variants` |
| R2c-09 | Low | Free-text fields other than the description had no charset limits (a multi-line "SYSTEM:" name was accepted) | Confirmed | Constrained patterns for names, colours, sizes, locations, imprint areas and pricing version; the description stays free text and labelled untrusted | `test_strict_types_and_uniqueness` |
| R2c-10 | Low | Test gaps (catalog budget validator, 504/400/429, ConnectError, gzip and size cap, `errors: []`, null data, correlation ID, `tool_error` audit) | Confirmed | All added | `test_more_status_codes[3]`, `test_connect_error_retried`, `test_gzip_and_size_cap_refused`, `test_empty_errors_list_is_fine_and_null_data_is_not`, `test_correlation_id_forwarded`, `test_domain_errors_are_audited_as_tool_errors` |
| R2c-11 | Low | Spec wording on run charges was ambiguous | Confirmed | Spec clarified (per unit × colour × location) | — |
| Info | — | The simulator accepted a key without `Bearer`; colour words did not match in search; Keycloak description omitted catalog; stale pyproject comment; threat model and test plan did not cover Phase 2 | Confirmed | All fixed; threat model gains X1–X5 for integration threats | `test_simulator_requires_bearer_scheme` |
| Info | — | E501 exempted for `tests/**` | Accepted | A deliberate readability trade-off for tabular test data. Production code keeps the 110-character limit | — |
| Info | — | Field suggestions leak schema names; a JSON-string body gives 500 (Strawberry) | Accepted | Simulator-only and behind the API key | — |

## Post-fix verification (2026-12-10)
- `make lint` and `make typecheck`: clean (68 files).
- `make test`: **424 passed** (coverage 85%).
- Stack rebuild, E2E and demo: see `docs/PROJECT_STATUS.md`.
