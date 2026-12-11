# Phase 4b review: purchase-order drafts and human approval bound to a payload digest

Date: 2026-12-11.

**How the review ran:**
- One **separate reviewer subagent**, starting from a fresh context with read-only instructions. It did not write this code and was told never to call the paid Anthropic API.
- **What it ran:**
  - the 4b unit and integration tests (18 passed) and the E2E suite (49 passed);
  - 7 scratch integration probes against real Postgres;
  - live Keycloak and API probes.
- The main agent verified each finding before fixing it. **Human review:** not performed.

| ID | Sev. | Finding | Verified | Resolution | Regression test |
|---|---|---|---|---|---|
| R4b-01 | **Medium** | The replay verified the stored quote *document*, but the expiry gate and the approval expiry read the row's `expires_at` column. Extending that column revived an expired quote through draft, submit and **approval** | **Reproduced** by the reviewer (probe: APPROVED) | Every value now comes from the verified document. The row's indexed columns (id, verdict, total, currency, expiry) must agree with it, or the call fails with `QUOTE_INTEGRITY_ERROR`. The approval's quote expiry comes from the draft content, which the digest binds | `test_row_columns_must_agree_with_the_verified_document[expires_at]`, contract `test_integrity_failure_is_audited_as_upstream_error`. Mutation check: removing the check fails 4 tests |
| R4b-02 | Low | Row `currency` was not checked. Quote A's document and evidence copied into row B were accepted (`quote_id` was excluded from the comparison) | Reproduced | Same fix: the currency and `quote_id == row.id` are compared | `test_row_columns_..._[currency]`, `test_document_copied_into_another_row_is_refused` |
| R4b-03 | Low | A row/document mismatch, or lines not adding up, raised `QUOTE_NOT_ACTIONABLE` (`tool_error`) instead of `QUOTE_INTEGRITY_ERROR` (`upstream_error`) | Reproduced | Both raise `QuoteIntegrityError` | `test_row_columns_..._[merchandise_total-grand_total]` |
| R4b-04 | Low/Med | A tampered `approval_requests.payload` was shown to the manager, and approval succeeded because the manager echoed the stored digest | Reproduced | Before any decision, the payload must hash to its digest **and** the draft must still produce the same payload; otherwise 409 `APPROVAL_INTEGRITY_ERROR`. Views carry `integrity_verified` | `test_tampered_approval_payload_cannot_be_approved` |
| R4b-05 | Low | A decision on an expired request returned 409 but left the status `PENDING` (the transaction was rolled back) | Reproduced | Expiry is committed in its own transaction before deciding | `test_failed_decision_on_an_expired_request_records_expired` |
| R4b-06 | Low | No decision logging: failed attempts were not attributed to anyone | Read | `approval_decision` and `approval_decision_refused` logs carry the actor, approval ID, error code and correlation ID | — |
| R4b-07 | Low | No contract tests for the drafting tools | Read | Added: scope enforcement with an `orders:read`-only token, schema pattern, identity from the token, audit rows including the `upstream_error` integrity case | `tests/contract/test_orders_drafting_contract.py[2]` |
| R4b-08 | Info | A concurrent identical `create_draft` could lose with `DRAFT_EXISTS` instead of getting the idempotent result | Not reproduced | On a unique-constraint race, the winner is re-read and returned if the requester and customer match | — |
| R4b-09 | Info | Draft content was merged into the top level of the payload, so a future key could override a bound field | Read | Content is nested under `content` | `test_digest_is_canonical_and_binds_every_field` |
| R4b-10 | Info | With a single ops manager, that manager's own requests could never be approved | Live | A second manager (`otto.ops`) was added. Approval scoping is documented (any manager decides any request) | E2E `test_self_approval_refused` (Otto approves Olivia's request) |
| R4b-11 | Info | Draft content and approval payloads are mutable at the DB level | Read | Documented. Tampering is detected (R4b-04) and must be re-checked at execution in 4c | 4c |

## Checked and found sound by the reviewer
- **Separation of duties** in three layers: the API pre-check, the guarded UPDATE predicate and the DB CHECK.
- **One winner:** decide is one guarded UPDATE.
- **Submit** takes a row lock and is idempotent.
- **`orders:approve`** cannot be obtained by the agent, through client credentials or token exchange, and there is no approve tool.
- **Identity:** taken only from the verified token; body identity fields are rejected.
- **Ownership:** an unknown quote and another user's quote look the same; drafts are filtered by requester.
- **Replay core:** evidence digest, call-by-call argument matching, an exhaustion check, full-field comparison, and fail-closed behaviour on rule changes.
- **Canonical JSON** is unambiguous.

## Post-fix verification (2026-12-11)
- `make lint` and `make typecheck`: clean.
- `make test`: **591 passed**.
- `make up`, then Keycloak recreated and `make seed`: 7 customer assignments.
- `make test-e2e`: **50 passed**.
- `make demo`: complete.
- **Mutation checks killed:** digest binding, quote ownership, replay verification, row/document agreement.
