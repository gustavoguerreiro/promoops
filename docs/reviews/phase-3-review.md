# Phase 3 review: agent orchestration and deterministic fulfillment quote

Date: 2026-12-10.

**How the review ran:**
- One **separate reviewer subagent**, starting from a fresh context with read-only instructions. It did not write this code. It was told never to call the paid Anthropic API.
- **What it ran:**
  - the Phase 3 unit, contract and integration tests (127 passed);
  - the E2E suite against the running stack (30 passed);
  - the models-vs-migrations check, ruff and mypy (all clean);
  - its own scratch probes (5 tests), plus a live-stack probe.
- The main agent verified each finding before fixing it. **Human review:** not performed.

| ID | Sev. | Finding | Verified | Resolution | Regression test |
|---|---|---|---|---|---|
| R3-01 | **Medium** | Budgets were checked only before the *next* model turn. Tools requested by the turn that exhausted the budget still ran. This included the quote workflow, which **persisted a quote** in a run reported as `budget_exceeded` | **Reproduced** by the reviewer (`max_model_turns=1`: 1 quote saved, 5 MCP calls) | `BudgetTracker.before_tools()` checks turns left, tokens and cost before any tool of a turn runs | `test_budgets_stop_the_run[4]` (now asserts no tool ran and nothing was stored), `test_quote_requested_in_the_last_allowed_turn_is_not_run`. Mutation check: reverting the fix fails 4 tests |
| R3-02 | Medium | The "conservative" rate for unpriced models came from a small table. Fable 5.x was missing, so a Fable run was under-estimated by up to 50% | Reproduced | Every current model priced. Configured models without a pricing row are refused at startup | `test_unpriced_models_are_refused_by_configuration_and_fable_is_priced`, `test_fallback_attempts_are_priced_per_model_and_unknown_models_conservatively` |
| R3-03 | Medium | The agent's business calendar had **no holidays**, while logistics-mcp had them (set in compose). With 11 business days from 2026-12-10, the agent's deadline was Christmas Day (12-25) instead of 12-28 | **Reproduced live** | One holiday list in code (`promoops/logistics/holidays.py`), the default for both settings classes and the orchestrator. The same override variable (`PROMOOPS_BUSINESS_HOLIDAYS`) applies to both. The compose override was removed. A further gap, found by the new E2E test: an orchestrator built without an explicit calendar still defaulted to no holidays. Fixed too | `test_calendar_parity.py[3]`, `test_company_holidays_shift_the_deadline`, E2E `test_quote_uses_the_shared_holiday_calendar` |
| R3-04 | Medium | Two problems: a non-streaming client with a 120 s timeout and 2 retries could outlast the run timeout; and `max_output_tokens_per_turn` up to 64,000 makes the SDK raise `ValueError` (streaming required) | Reproduced (SDK `ValueError`) | Per-turn output capped at 21,000 (RunBudget and settings). The SDK timeout is the run timeout, with at most 1 retry. Documented that attempts the SDK aborts report no usage | Budget bounds test |
| R3-05 | Low/Med | The MCP token is fixed for the whole run; a cached token could have about 31 s left | Read | Tokens must stay valid for the run timeout + 30 s. A token lifespan shorter than that fails at connect time | — (documented) |
| R3-06 | Low | Two grounding false negatives: `$.01` was not extracted; figures inside upstream free text (names, filenames) counted as trusted | Reproduced | The regex accepts a leading `.`. Only structured strings count as trusted (decimals, ISO dates, UUIDs, upper-case codes), plus our own assumption text. Workflow-internal MCP results join the evidence | `test_grounding_review_cases`. Mutation check: reverting it fails |
| R3-07 | Low | Error paths: (a) a recorder failure escaped and left the run at `running`; (b) one non-domain tool exception killed the run; (c) an expired carrier quote would violate the expiry CHECK; (d) DB errors could log bound parameters | Read (a, b, d); (c) by CHECK analysis | (a) step and finish recording fail open (logged); a start failure aborts before any call. (b) Unexpected tool exceptions become `INTERNAL_ERROR` for that call only. (c) Expired carrier options are skipped, and `CARRIER_QUOTE_EXPIRED` is raised if all are expired. (d) `hide_parameters=True` on every engine | `test_recorder_failures_do_not_lose_the_answer[2]`, `test_recorder_start_failure_aborts_before_any_call`, `test_unexpected_tool_failure_spares_sibling_calls`, `test_expired_carrier_options_...`, `test_all_expired_carrier_rates_...` |
| R3-08 | Low | A declined fallback attempt without a `model` field was priced as the fallback model | Read (SDK types) | `message` iterations default to the requested model | `test_declined_attempt_without_model_is_priced_as_the_requested_model` |
| R3-09 | Low | Test quality: (a) the budget test did not assert that tools did not run; (b) the digest test hard-coded the decoration; (c) a tautological test; (d) missing negatives | Read | (a) and (b) fixed; (c) removed. (d) Added: currency mismatch, destination mismatch, expired rates, recorder failures, multi-scope token, calendar parity | Listed above |
| R3-10 | Low | Spec/code drift: step kind, missing columns and error codes, a per-step log line promised but absent, a stale status doc | Read | Spec updated. Per-step `agent_step` log line added (no arguments or prompts) | — |
| R3-11 | Info | The agent client can mint a multi-scope (two-audience) token; containment relies on the servers' exclusive-audience check | Reproduced (401) | Kept; now covered by a test | E2E `test_multi_scope_agent_token_is_rejected_everywhere` |
| R3-12 | Info | The evidence digest did not cover the business date, and Phase 4 must not trust stored totals from a hash alone | Read | The business date is now in the digest. Phase 4 will recompute the quote from stored evidence before drafting a PO (noted in KNOWN_LIMITATIONS) | `test_evidence_digest_is_canonical` |

## Checked and found sound by the reviewer
- **Allowlist:** exact name matching (`catalog__x__y`, case and Unicode tricks fail). Workflow calls are limited to a fixed set. The asset-link tool is never exposed.
- **Model input:** `extra="forbid"` rejects model-supplied figures.
- **Tokens:** one token per scope, never in model context, steps or logs.
- **Tool results:** parallel results are returned in call order, in a single message.
- **Anthropic provider:** append-only transcript with thinking blocks echoed; the request shape matches the current API.
- **Quote maths:** carton and weight maths, Decimal totals, and the DB `grand = merchandise + freight` CHECK.
- **Persistence:** the digest reproduces from stored evidence; migration and models match.

## Post-fix verification (2026-12-10)
- `make lint` and `make typecheck`: clean (93 files).
- `make test`: **549 passed** (coverage 86%).
- `make up` (images rebuilt): all 12 services healthy.
- `make test-e2e`: **32 passed**.
- `make demo`: complete, including steps 24–25.
- Mutation checks killed: budget-before-tools, structured-string grounding, untrusted keys, deadline filter, cost budget, allowlist, freight evidence check.
- **Not run:** the paid `live_llm` test (needs explicit human approval).
