# Hands-on exercises

Practice changes that build real familiarity with the code before an interview. Each one lists the files involved and how to know it worked. Do them on a branch and throw the branch away afterwards.

1. **Break the audience check and watch the tests catch it.**
   - In `src/promoops/mcp_servers/orders/__main__.py` and `inventory/__main__.py`, set `exclusive_audience=False`, then rebuild with `make up`.
   - Run `uv run pytest tests/unit/test_jwt_verifier.py` (what still passes, and why: the unit tests build the validator directly) and `make test-e2e`: `test_token_with_both_scopes_rejected_by_both_servers` should now fail.
   - Why does `make demo` step 14 not change? (Its token has only one audience.)
   - Explain why (D-12 in FAILURES_AND_FIXES).
2. **Add an optional input to `check_stock_availability`.**
   - For example, a `max_warehouses` bound. Touch `src/promoops/inventory/schemas.py`, the domain rule and the contract test snapshot.
   - Why is a new optional field allowed, and a newly *required* one not (`docs/mcp/compatibility-policy.md`)?
3. **Make the model "lie" and see the grounding check.**
   - In a unit test with `ListProvider`, return a final answer that contains a price absent from the evidence.
   - Find where `ungrounded_figures` reports it (`src/promoops/agent/grounding.py`).
4. **Follow the ERP commit-then-hang.**
   - The simulator commits an order for fixture customer C1009 and then never answers (spec 4c, FR-4c-1).
   - Read how `tests/e2e/test_execution_e2e.py` drives it, run that test, and follow the state from `EXECUTION_UNCERTAIN` to the reconciler's conclusion in `src/promoops/purchasing/execution.py`.
5. **Stop a dependency by hand.**
   - `docker compose stop legacy-erp`, then open the Orders page and the Integrations page.
   - Run `make jobs`, then `docker compose start legacy-erp` and `make jobs` again. Compare with `tests/failure/test_failure_injection.py`.
6. **Read a query plan.**
   - Follow `docs/performance/DATABASE.md` to build the scratch database.
   - Drop `ix_tool_invocations_correlation_id` and rerun Q2. Explain the plan change.
7. **Prove a NetworkPolicy.**
   - On Kind (`make k8s-up`), exec into the dashboard pod and try to reach Postgres. Then do the same from inventory-mcp.
   - Which policy allows one and denies the other (`infrastructure/helm/promoops/templates/networkpolicies.yaml`)?
8. **Trace one run.**
   - `make obs-up`, ask the assistant a question, then find the trace in Jaeger.
   - Which spans come from which service? Which attributes did the redacting exporter remove (`src/promoops/telemetry.py`)?
9. **Explain a review finding in your own words.**
   - Pick R7S-01 or R7A-02 from `docs/reviews/phase-7a-review.md`.
   - Describe the attack or the failure, and why the fix closes it, without looking at the record.
