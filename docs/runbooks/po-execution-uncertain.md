# Runbook: purchase order execution in an uncertain state

**Impact:** an approved purchase order may or may not exist in the ERP. PromoOps never resends an uncertain order (that could duplicate it). It reconciles by looking the order up by its client reference.

## Symptoms
- The approval's execution status is `EXECUTION_UNCERTAIN` (Approvals → Approved, or Audit → Approvals and execution).
- `submit_approved_purchase_order` audit rows (`tool_invocations`) carry `error_code = EXECUTION_UNCERTAIN`.
- `NEEDS_ATTENTION` means reconciliation could not settle it: a reference conflict, or repeated "not created".

## Confirm
```bash
docker compose exec postgres psql -U promoops -d promoops -c "select approval_id,client_reference,status,attempts,last_error_code,updated_at from po_executions where status in ('EXECUTION_UNCERTAIN','NEEDS_ATTENTION') order by updated_at;"
docker compose logs --since 30m worker | grep -E '"(po_reconciled|po_reconcile_skipped_stale|po_execution_outcome_discarded)"'
```
```promql
sum by (status) (increase(promoops_job_runs_total{job_name="reconcile_executions"}[1h]))
sum by (outcome) (rate(promoops_integration_calls_total{integration="legacy_erp"}[5m]))
```
In Jaeger (tracing on), the original submission's trace shows whether the ERP call timed out after sending: search service `promoops-orders-mcp`, operation `mcp.tool`, tag `tool=submit_approved_purchase_order`.

## Recover
1. Make sure the ERP is reachable ([ERP unavailable](erp-unavailable.md)). Reconciliation needs it.
2. Wait for the scheduled `reconcile_executions` job (every 120 s), or run it now with `make reconcile`. It finds the order by client reference:
   - **found:** `SUBMITTED`, with the ERP PO number;
   - **not found after the grace period:** `NOT_SENT`, and the requester may submit again (same idempotency key, no duplicate);
   - **conflict:** `NEEDS_ATTENTION`.
3. `NEEDS_ATTENTION` needs a person:
   - look the reference up in the ERP;
   - if the order exists with different content, cancel it in the ERP or accept it;
   - record the decision.
   
   Never change `po_executions` by hand to force a resend. The design (ADR-0005, spec 4c) depends on it never being resent.
