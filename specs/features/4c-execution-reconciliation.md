# Feature 4c — Idempotent execution of approved purchase orders, and reconciliation

Status: **Locally verified, Independently reviewed** (2026-12-11; see `docs/reviews/phase-4c-review.md`). Phase 4, slice c. Related: ADR-0005, spec 4b, spec 2a (legacy ERP), FR-10, SEC-04.

## 1. Problem statement
An approved draft (4b) must reach the legacy ERP **exactly as approved, at most once as a business effect**, even when:
- the network drops after the ERP committed the order;
- the caller retries;
- two calls race;
- a process crashes mid-call.

A timeout must never be read as "failed" (blind retry → duplicate order) or as "succeeded" (a phantom order).

## 2. Business context [I]
A duplicate PO in a supplier's ERP becomes duplicate production and an invoice dispute. A PO wrongly believed sent misses the customer's in-hands date. Operations would rather see "uncertain, being checked" than either.

## 3. Functional requirements
| ID | Requirement |
|---|---|
| FR-4c-1 | The ERP contract gains `SubmitPurchaseOrder` (client reference, customer, currency, in-hands date, lines, order total) and `FindOrderByClientReference`. The simulator is **idempotent by client reference**: a repeat returns the existing order (`duplicate=true`); the same reference with a different total is an in-band conflict. Customer `C1009` triggers commit-then-hang (the response never arrives in time); `C1008` triggers an in-band rejection (credit hold). Both are simulator-only fixtures |
| FR-4c-2 | orders-mcp `submit_approved_purchase_order(approval_id, idempotency_key)` [`orders:execute`]. Preconditions: the caller is the draft's requester; the approval is `APPROVED`; the quote expiry bound in the draft content has not passed; the approval payload **re-hashes to its digest and is recomputed identically from the current draft** (review R4b-11) |
| FR-4c-3 | **Claim before send:** an `po_executions` row is inserted with `UNIQUE(approval_id)` and `UNIQUE(requester, idempotency_key)` (review R4c-05), status `IN_PROGRESS`, and committed **before** the ERP call. The same approval with the same key returns the recorded state, with no second ERP call. The same approval with another key → `EXECUTION_EXISTS`, except while it is `NOT_SENT`: then its requester may retry under a new key, because nothing reached the ERP and the ERP dedupes on the client reference (review R7A-02). The same key for another approval → `IDEMPOTENCY_KEY_REUSED` |
| FR-4c-4 | Outcome mapping, with no automatic retry of the send (review R4c-02): |
| | - ERP accepted, or duplicate with the same total → `SUBMITTED` (ERP PO and factory order numbers recorded) |
| | - In-band business rejection (codes 100, 210, 220) → `REJECTED` (terminal) |
| | - Reference conflict (230; an order exists with other content) → `NEEDS_ATTENTION` |
| | - ERP authentication failure (105) → `NOT_SENT` (nothing was created; retry after fixing the credential) |
| | - Connection refused (provably never sent) → `NOT_SENT` |
| | - Timeout, 5xx (`ERP_HTTP_5XX`), SOAP fault (`ERP_FAULT`), unknown in-band code, broken or unexpected response → **`EXECUTION_UNCERTAIN`** |
| FR-4c-5 | Retrying a `NOT_SENT` execution with the same key re-claims it atomically and sends again. An `EXECUTION_UNCERTAIN` one is **never** re-sent by the tool: it returns its status and tells the caller that reconciliation will resolve it |
| FR-4c-6 | **Reconciliation job** (`python -m promoops.ops.reconcile`, `make reconcile`). For executions that are `EXECUTION_UNCERTAIN`, or `IN_PROGRESS` and older than 2 minutes (crash), it queries `FindOrderByClientReference`: |
| | - found with the same total → `SUBMITTED`; |
| | - found with a different total → `NEEDS_ATTENTION` (a human decides); |
| | - not found, and the last attempt is at least 60 s old (`NOT_FOUND_GRACE`) → `NOT_SENT`, which allows a safe retry; after 3 attempts → `NEEDS_ATTENTION`; |
| | - ERP unreachable → unchanged. |
| | Each update is guarded on status, attempts and `updated_at`, so a conclusion that went stale while the lookup ran is dropped (review R4c-01). Each change is recorded on the row (`reconciled_at`, `attempts`, `last_error_code`) and logged |
| FR-4c-7 | orders-mcp `get_purchase_order_execution(approval_id)` [`orders:read`], requester only. The agent's allowlist gains both execution tools, and delegated orders tokens also request `orders:execute`. A scripted scenario drives execution |

## 4. Non-functional requirements
- **ERP submit timeout:** 3 s, one attempt (no retry policy on send). Lookups use the normal read policy.
- **Our idempotency key towards the ERP** is the draft's `client_reference`. The caller's `idempotency_key` (`^[A-Za-z0-9_-]{16,64}$`) protects our own endpoint.
- **What goes to the ERP:** the payload sent is derived from the approved payload only: lines, total, customer, currency and in-hands date.

## 5. Contracts
**`submit_approved_purchase_order`** → `PurchaseOrderExecutionView`:
- `execution_id`, `approval_id`, `client_reference`, `status`;
- `erp_purchase_order_number` (as `PO-<n>`), `erp_factory_order_number`;
- `amount`, `currency`, `attempts`, `last_error_code`;
- `created_at`, `updated_at`, `message`.

**Errors:**
- `APPROVAL_NOT_FOUND` (an unknown approval, or one that is not yours);
- `APPROVAL_NOT_APPROVED`, `QUOTE_EXPIRED`, `APPROVAL_INTEGRITY_ERROR` (`upstream_error`);
- `EXECUTION_EXISTS`, `IDEMPOTENCY_KEY_REUSED`, `ERP_CONTRACT_VIOLATION` (outside the WSDL's bounds; checked before any claim);
- `INVALID_ARGUMENT`, `FORBIDDEN`, `TIMEOUT`, `INTERNAL_ERROR`.

ERP outcomes are statuses, not errors. An execution that is in progress is returned with status `IN_PROGRESS`. The audit row records every status except SUBMITTED in `error_code` (review R4c-06).

## 6. Authorization
- **New scope:** `orders:execute`. Audience orders-mcp; roles sales_rep and ops_manager. Machine identities never hold it.
- **The gate** is the human approval (4b), together with requester-only execution.

## 7. Data model (migration 0007)
**`po_executions`:**
- `id`, `approval_id` (FK, UNIQUE), `draft_id`, `requester`, `client_reference`, `idempotency_key` (UNIQUE per requester, review R4c-05), `payload_digest`, `amount`, `currency`;
- `status` ∈ {IN_PROGRESS, SUBMITTED, REJECTED, EXECUTION_UNCERTAIN, NOT_SENT, NEEDS_ATTENTION};
- `erp_purchase_order_number`, `erp_factory_order_number`, `attempts` ≥ 1, `last_error_code`;
- `created_at`, `updated_at`, `submitted_at`, `reconciled_at`;
- **CHECK:** ERP numbers are present when `SUBMITTED`, allowed for `NEEDS_ATTENTION` (kept for the person resolving it), and absent otherwise.

**ERP schema:** `ORDREF` (client reference → order) and a PO-number sequence.

## 8. Failure scenarios
| Scenario | Result |
|---|---|
| ERP commits, then the response is lost (C1009) | `EXECUTION_UNCERTAIN` → reconciliation → `SUBMITTED`; never two orders |
| Caller retries with the same key while uncertain | Same status, no send |
| Crash after claim, before send | `IN_PROGRESS` older than 2 min → reconciliation → `NOT_SENT` → a retry is allowed |
| Draft or approval tampered after approval | `APPROVAL_INTEGRITY_ERROR`; nothing claimed or sent |
| Two concurrent executions of one approval | One claim wins; the other gets `EXECUTION_IN_PROGRESS` or the recorded result |

## 9. Security considerations
- **Exactly-once is not claimed:** delivery is at-least-once, made idempotent by the ERP key, with explicit uncertainty (ADR-0005).
- The agent can execute only approvals of the person it acts for, and only after a human approved them.
- The execution payload is re-derived from, and checked against, the approved digest.

## 10. Acceptance criteria
| ID | Criterion |
|---|---|
| AC4c-01 | Approve, then execute → `SUBMITTED`, with an ERP PO number readable via `get_order_status` (E2E) |
| AC4c-02 | The C1009 path: `EXECUTION_UNCERTAIN`; a retry does not resend; reconciliation → `SUBMITTED`; the ERP holds exactly one order for the reference (E2E) |
| AC4c-03 | The C1008 path → `REJECTED`. A connection refused → `NOT_SENT`; a retry with the same key → `SUBMITTED` (integration) |
| AC4c-04 | Idempotency matrix: same key, other key, key reuse, concurrent claims (integration) |
| AC4c-05 | Tampered draft or approval → `APPROVAL_INTEGRITY_ERROR`, no claim (integration) |
| AC4c-06 | Only the requester, holding `orders:execute`, can execute; `sam.support` cannot (E2E) |

## 11. Testing strategy
- **Unit:** outcome mapping, and the ERP payload derived from the approved payload.
- **Integration:**
  - the execution service with a fake ERP covering every outcome;
  - concurrency;
  - reconciliation;
  - the real SOAP simulator in the contract suite.
- **E2E:** the full flow with real users, including C1009 + `make reconcile`.

## 12. Trade-offs
- **No automatic retry of the send:** this adds latency for operations staff in the rare uncertain case, but no duplicate risk.
- **Reconciliation is an explicit job** (Phase 5 schedules it with Celery), not hidden inside the request path.
