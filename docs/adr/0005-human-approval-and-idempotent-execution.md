# ADR-0005: Human approval bound to payload digest; idempotent execution with explicit uncertainty

- Status: **Accepted**, implemented in Phases 4b and 4c (specs 4b and 4c; tests `tests/integration/test_purchasing.py`, `tests/integration/test_execution.py`). Revised in Phase 7a: a `NOT_SENT` execution may be retried by its requester under a new key (review R7A-02).
- Context: PO execution is a financial side effect on a legacy ERP that may time out after committing.

## Decision
- `ApprovalRequest` stores `requester_sub`, `draft_id`, the canonical JSON payload, its SHA-256 `payload_digest`, `amount`, `currency`, `expires_at` and `status`.
- Approval is an API action requiring `orders:approve`, a human user token (not a service account) and `approver_sub != requester_sub`. There is no MCP tool for it.
- Transitions are atomic SQL updates with a status precondition (`UPDATE ... WHERE status='PENDING' RETURNING`), so concurrent approve/reject requests resolve to exactly one winner.
- Execution recomputes the digest from current draft data and rejects a mismatch. It claims a `po_executions` row with `UNIQUE(approval_id)` and a client-supplied idempotency key (same key + different payload → 409).
- An ERP call timeout after send sets `EXECUTION_UNCERTAIN`. A reconciliation job queries the ERP by our client reference number before any retry.
- Exactly-once is **not** claimed. Delivery is at-least-once, with idempotent processing keyed by our reference number. The simulator honours that key.
