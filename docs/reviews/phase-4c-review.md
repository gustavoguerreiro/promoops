# Phase 4c review: idempotent execution of approved purchase orders, and reconciliation

Date: 2026-12-11.

**How the review ran:**
- One **separate reviewer subagent**, starting from a fresh context with read-only instructions. It did not write this code and was told never to call the paid Anthropic API.
- **What it ran:**
  - the execution integration and ERP contract tests (12 passed) and the E2E suite (53 passed);
  - live probes against the SOAP simulator (bad password, schema-invalid orders, 8 parallel submits of one reference), Keycloak and orders-mcp;
  - two Testcontainers probes, for the reconciler ABA race and the claim/send gap.
- The main agent verified each finding before fixing it. **Human review:** not performed.

**Overall verdict from the reviewer:** no code path sends a second ERP order; the simulator's idempotency holds under concurrency.

| ID | Sev. | Finding | Verified | Resolution | Regression test |
|---|---|---|---|---|---|
| R4c-01 | **Medium** | The reconciler's optimistic update checked only `status`. A stale "not found" could overwrite a later retry that had committed (ABA). `execute()` also silently discarded its outcome when it lost a race | **Reproduced** by the reviewer (`FINAL NOT_SENT NOT_FOUND_IN_ERP 2`) | The reconciler guards on status, attempts **and** `updated_at`, and drops stale conclusions. `execute()` guards on its attempt and logs a discarded outcome | `test_reconciler_drops_a_stale_conclusion`. Mutation check: removing the guard fails 2 tests |
| R4c-02 | **Medium** | Every in-band ERP error became terminal `REJECTED`. An authentication failure (105) burned the approval, and a reference conflict (230) was reported as "not created" although an order exists | Reproduced (live) | Only the allowlisted business rejections (100, 210, 220) map to `REJECTED`. 105 → `NOT_SENT` (retryable after fixing the credential). 230 → `CONFLICT` → `NEEDS_ATTENTION`. Unknown codes → `UNCERTAIN` | `test_in_band_codes_are_classified_conservatively`, contract `test_bad_credentials_mean_not_sent`, the conflict assertion |
| R4c-03 | Low | Integrity was verified in the claim transaction, but the payload was re-read in a new session and sent without re-hashing. Amount and currency came from columns outside the digest | Reproduced | The claim returns the payload it verified. It is re-hashed against the claimed digest right before sending. Amount and currency come from the payload | `test_tampered_approval_payload_is_never_sent` |
| R4c-04 | Low | Orders outside the WSDL's bounds faulted deterministically, then looped UNCERTAIN → NOT_SENT → retry forever. Faults and 5xx shared one error code | Reproduced (live) | Contract bounds (≤ 50 lines, quantity ≤ 1,000,000, amounts) are checked before any claim (`ERP_CONTRACT_VIOLATION`). After 3 attempts that end not-created, the reconciler escalates to `NEEDS_ATTENTION`. Distinct codes: `ERP_FAULT`, `ERP_HTTP_5XX` | `test_orders_outside_the_erp_contract_are_refused_before_claiming`, `test_repeatedly_not_created_escalates` |
| R4c-05 | Low | Idempotency keys were globally unique: an existence oracle across users, and the agent's predictable key could be squatted | Read | `UNIQUE(requester, idempotency_key)`. Unique-constraint races are mapped by constraint name | `test_submit_and_idempotent_replay` (key reuse), `test_two_keys_racing_on_one_approval` |
| R4c-06 | Low | Audit rows said `success`, with no code, for REJECTED, UNCERTAIN and NOT_SENT executions | Live | The tool runner accepts a `result_code`; every status except SUBMITTED is recorded in the audit `error_code` | E2E `test_commit_then_hang_is_resolved_by_reconciliation` (audit has `EXECUTION_UNCERTAIN`) |
| R4c-07 | Low | Spec drift (`EXECUTION_IN_PROGRESS`, the grace period) | Read | Spec updated | — |
| R4c-08 | Low | Weak tests: an empty concurrency assertion, shared-DB counters, the connection-refused test accepted UNCERTAIN, missing negatives | Read | Strengthened all of them (exact per-row assertions, NOT_SENT asserted with a 5 s timeout). Added payload tampering, a two-key race, a parallel-submit contract test, 105/230 classification and the E2E audit check | Listed above |
| R4c-09 | Info | NEEDS_ATTENTION dropped the ERP numbers | Read | Numbers are kept for NEEDS_ATTENTION (the CHECK was adjusted) | `test_stale_in_progress_and_total_mismatch` |
| R4c-10 | Info | Every delegated orders token carries `orders:execute` | Read | Accepted and documented: abuse needs the UUID of the requester's own approved order, after a human approved it | — |
| R4c-11 | Info | The ERP rounds unit prices to 4 decimals | Read | Already mitigated (charges sent as one unit). Merchandise tier prices have at most 4 decimals. Documented | Contract `test_submit_is_idempotent_by_client_reference` (the lines sum to the total) |

## Checked and found sound by the reviewer
- **Simulator idempotency:** 8 parallel submits → 1 ACCEPTED and 7 DUPLICATE, all with the same PO.
- **Claim before send:** committed first; same-key races serialize; a NOT_SENT re-claim takes a lock and re-checks the preconditions.
- **What counts as NOT_SENT:** only a refused connection (no request bytes written). No retries in httpx or zeep, and the submit path bypasses the retry policy.
- **Uncertain cases:** timeouts, read errors, reused pooled connections and 5xx are all treated as UNCERTAIN.
- **Thresholds:** the stale threshold (2 min) is far above the send (3 s) and tool (15 s) timeouts.
- **Gating:** Keycloak role gating for `orders:execute` holds, and execution is requester-only.
- **Errors:** no SOAP bodies or credentials in errors.

## Post-fix verification (2026-12-11)
- `make lint` and `make typecheck`: clean.
- `make test`: **611 passed**.
- Fresh install (`make clean && make up && make seed`).
- `make test-e2e`: **53 passed**.
- `make demo`: complete.
- **Mutation checks killed:**
  - uncertainty mapped as not-sent;
  - replay that resends;
  - a missing integrity check;
  - a missing reconciler guard.
