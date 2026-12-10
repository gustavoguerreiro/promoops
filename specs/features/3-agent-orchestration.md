# Feature 3 — Agent orchestration and deterministic fulfillment quote

Status: **Locally verified, Independently reviewed** (2026-12-10; see `docs/reviews/phase-3-review.md`). Phase 3. Related: PRD §5 (primary scenario), FR-08, FR-09, ADR-0006 (provider abstraction), ADR-0004 (token audiences), specs 2a–2d (the MCP servers this agent uses).

## 1. Problem statement
Phases 1–2 built four MCP servers. Nothing yet answers the primary scenario end to end:

> "I need 2,000 customized blue water bottles delivered to Miami within 10 business days. Can we fulfill this order?"

Answering it needs a **component that chooses tools** (the LLM) and a **component that owns the numbers** (Python):
- stock per warehouse;
- decoration and production time;
- freight from each shipping warehouse;
- merchandise price;
- a feasibility verdict against a business-day deadline.

The model must never compute or invent business figures, and must keep working safely when a tool result carries a prompt injection.

## 2. Business context [I]
A sales representative needs a fast, *grounded* answer they can repeat to a customer.
- **What makes it grounded:** a verdict, the figures behind it, how fresh the data is, the assumptions made and the risks.
- **What follows:** a quote the customer can act on, which later (Phase 4) becomes a PO draft that a manager approves.
- **Quote status:** non-binding. Quotes expire because carrier rates and inventory move.

## 3. Functional requirements
| ID | Requirement |
|---|---|
| FR-3-1 | `LLMProvider` abstraction with two implementations: `AnthropicProvider` (official `anthropic` SDK) and `ScriptedProvider`. The scripted provider is deterministic, needs no network or key, and is labelled **simulated** everywhere it appears. Mode is explicit (`PROMOOPS_AGENT_LLM_MODE=anthropic\|scripted`), with **no silent fallback** between modes |
| FR-3-2 | The orchestrator runs a **manual tool-use loop**: model turn → execute the requested tools → return **all** results in one message → repeat until the model ends its turn or a budget stops the run |
| FR-3-3 | Tools reach the model only through an **allowlist**. They are discovered live from the MCP servers over Streamable HTTP and namespaced `<server>__<tool>`. `catalog__get_product_asset_link` is deliberately **excluded**: a presigned URL is a bearer capability and must not enter model context or provider logs |
| FR-3-4 | One OAuth token **per MCP server**: client credentials, the dedicated Keycloak client `promoops-agent` and exactly one read scope per token (exclusive audience). Tokens are cached until 30 s before expiry and never reach the model |
| FR-3-5 | A deterministic workflow tool, `quoting__prepare_fulfillment_quote` (§5), computes the fulfillment quote from MCP tool results using `Decimal` and the business calendar. The model supplies **inputs only** (SKU, quantity, decoration, destination ZIP, deadline in business days), never figures |
| FR-3-6 | Feasible and at-risk quotes are persisted (`quotes`) with an ID, an expiry, the pricing version and a SHA-256 **evidence digest** over the canonical inputs and tool outputs. Phase 4 will create PO drafts only from a quote ID |
| FR-3-7 | Budgets per run: model turns, tool calls, output tokens per turn (≤ 21,000, non-streaming), total tokens, estimated cost (USD) and wall-clock time. They are checked before every model turn **and before any tool of a turn runs** (review R3-01). When a budget is hit, the run stops with status `budget_exceeded`, and no further model or tool call is made |
| FR-3-8 | Usage and cost: input, output, cache-write and cache-read tokens, summed per attempt (fallback-aware). Cost comes from a **versioned pricing table** with an effective date and is always labelled *estimated* |
| FR-3-9 | Every run is recorded: `agent_runs`, plus `agent_steps` (each model turn and tool call, with outcome, error code, latency and tokens). MCP requests carry `x-correlation-id: <run_id>`, so the servers' own `tool_invocations` rows link back to the run. Recording steps and the run's final state is fail-open (logged), like read-tool auditing; failing to record the run's *start* aborts it before any call |
| FR-3-10 | A **grounding check** compares the figures in the final answer with figures present in trusted fields of the tool results, the question and the business date. Only structured values count (numbers, decimal strings, ISO dates, UUIDs, upper-case codes) plus our own deterministic assumption text; upstream free text (descriptions, names, ERP and carrier text) does not (review R3-06), so the workflow's internal MCP results are part of the evidence. Ungrounded figures are reported with the run; the check is a signal, not a proof |
| FR-3-11 | CLI `promoops-agent ask "<question>"` (and `make agent Q=...`) prints the answer, then the deterministic quote figures and a run summary (status, mode, model, turns, tool calls, tokens, estimated cost, grounding warnings) |
| FR-3-12 | The catalog exposes shipping attributes per product (`units_per_carton`, `carton_weight_lb`), because freight cannot be quoted without weight. This is an additive change to the 2c contract |

## 4. Non-functional requirements
- **Unit-test runs** use the scripted provider and fakes: no network, no key, no cost. The Anthropic provider is unit-tested against a mocked HTTP transport, which checks the exact request shape.
- **Live LLM test** (`-m live_llm`): opt-in and paid, so it runs **only with explicit human approval**, and is never part of `make test`.
- **Anthropic defaults:**
  - model `claude-opus-5-5`, configurable;
  - adaptive thinking;
  - `effort: high`, configurable;
  - non-streaming, with `max_tokens` 16,000 per turn;
  - `tool_choice: auto` (forced tool choice is rejected by this model);
  - automatic prompt caching (`cache_control: ephemeral`) over a stable prefix: tools sorted by name and a system prompt with no timestamps. The business date goes in the user message;
  - server-side refusal fallbacks (`fallbacks: "default"`, beta `server-side-fallback-2026-07-01`), which can be switched off with `PROMOOPS_AGENT_LLM_FALLBACKS=off`.
- **Conversation history is append-only.** Each assistant turn's `content`, including thinking and fallback blocks, is echoed back unchanged. This is required by preserved thinking, and is why the provider owns the transcript (ADR-0006 revision).
- **Tool timeouts:** 30 s per MCP call. MCP tokens must remain valid for the run timeout + 30 s (no mid-run refresh).
- **Business calendar:** the agent and logistics-mcp share one holiday list (`promoops/logistics/holidays.py`, overridable with `PROMOOPS_BUSINESS_HOLIDAYS`) (review R3-03).
- **Configured model** must have a pricing row; otherwise startup fails (review R3-02). A tool result is capped at 64 KiB of JSON; a larger result is replaced by `RESULT_TOO_LARGE`. Parallel tool calls run concurrently (at most 4 at a time).

## 5. Workflow tool contract: `quoting__prepare_fulfillment_quote`
| Input | Type / bounds |
|---|---|
| `sku` | Inventory SKU pattern |
| `quantity` | 1–100,000 |
| `decoration_method_code` | `^[A-Z]{2}$` |
| `imprint_colors` | 1–12, default 1 |
| `locations` | 1–4, default 1 |
| `destination_postal_code` | `^[0-9]{5}$` |
| `required_business_days` | 1–40 business days from today |

**Steps** (each step is a real MCP call with that server's token):
1. `catalog.price_product` gives the tier price, the merchandise total, `product_code` and the production business days.
2. `catalog.get_product_details` gives the shipping attributes.
3. `inventory.check_stock_availability` (split shipments allowed) gives the status and the allocation plan.
4. If stock can be fulfilled, `logistics.calculate_shipping_cost` is called once per allocated warehouse.
   - Inputs: cartons = ⌈qty / units_per_carton⌉, weight = cartons × carton_weight, ship date = production end.
   - Per shipment, choose the **cheapest service that arrives by the deadline**; if none does, choose the fastest and flag the miss.

**Dates:**
- Today's business date is in America/New_York. Production starts on the first business day on or after today.
- Ship date = production start + production business days.
- Deadline = production start + required business days.
- Delivery dates come from logistics-mcp (its business calendar).

**Verdict:**
- `NOT_FEASIBLE`, with reasons `INSUFFICIENT_STOCK`, `REQUIRES_SAFETY_STOCK`, `PRODUCTION_EXCEEDS_DEADLINE` or `DEADLINE_MISSED`.
- `AT_RISK`, with reasons `STALE_INVENTORY_DATA` or `NO_SCHEDULE_SLACK` (delivery on the deadline day itself).
- `FEASIBLE` otherwise.

**Output (summary):**
- `quote_id` and `expires_at`. Both are null for `NOT_FEASIBLE`. The expiry is the earlier of 72 h and the earliest carrier quote expiry.
- `verdict` and `reasons`.
- The dates: business date, production start, ship date and deadline.
- The inventory summary and the shipments: origin, quantity, cartons, weight, service, freight, delivery date, meets deadline, slack.
- The pricing lines, the merchandise total, the freight total, the grand total and the currency.
- `is_binding: false`, the assumptions, the source systems with their retrieval times, and `computed_at`.

**Errors:**
- `QUOTE_DEPENDENCY_FAILED: <upstream code>` when a step's tool fails, for example `QUANTITY_BELOW_MINIMUM` or `CARRIER_UNAVAILABLE`.
- `QUOTE_EVIDENCE_MISMATCH`: a tool result does not answer the question asked (SKU, quantity, origin, destination, weight, cartons, ship date or currency differ).
- `SHIPMENT_EXCEEDS_CARRIER_LIMITS` (over 500 cartons or 20,000 lb per consignment).
- `CARRIER_QUOTE_EXPIRED`: every carrier option has expired (expired options are otherwise skipped).
- `INVALID_ARGUMENT`.

## 6. Authorization
- **Agent identity:** Keycloak confidential client `promoops-agent`, which may request `inventory:read`, `orders:read`, `logistics:read` and `catalog:read` only. It has no write scope; none exists yet.
- **Enforcement:** each MCP server enforces token, audience, scope and its own validation. The allowlist is a **least-exposure** measure, not the security control: a tool hidden from the model is still protected by the server.
- **Phase 4 change:** the agent will act on behalf of a logged-in user through token exchange (ADR-0004), and approval stays a human API action.

## 7. Data model changes (migration 0005)
- **`agent_runs`:**
  - id, the request (`requested_by` and `question`, ≤ 2,000 chars) and its timing (`started_at`, `finished_at`);
  - the provider: `mode`, `provider_label`, `model`;
  - the outcome: `status`, `stop_reason`, `error_code`, `answer`;
  - counters: model turns, tool calls, and input/output/cache-write/cache-read tokens;
  - cost: `estimated_cost_usd` NUMERIC(12,6), `pricing_version`, `cost_includes_unpriced_model`;
  - `ungrounded_figures` and `unavailable_servers` (JSONB).
- **`agent_steps`:** id, run_id (FK), seq (unique per run), `kind` (`model_turn`/`tool_call`/`workflow_step`), `name`, `outcome`, `error_code`, `duration_ms`, input/output tokens, `arguments` (JSONB), `created_at`.
- **`quotes`:**
  - id, run_id (FK, nullable), the request (`sku`, `product_code`, `quantity`, `decoration` JSONB, `destination_postal_code`, `required_business_days`);
  - the result: `verdict`, the merchandise/freight/grand totals NUMERIC(14,2), `currency`, `pricing_version`;
  - the timing: `business_date`, `created_at`, `expires_at`;
  - `evidence_sha256` over the request, the business date and every tool call/result; the full `payload` JSONB (the canonical quote) and the `evidence` JSONB that reproduces the digest.
- **CHECK constraints:** statuses and verdicts must be one of the allowed values, totals ≥ 0, digest format.

## 8. Failure scenarios
| Scenario | Behaviour |
|---|---|
| The model calls a tool that is not on the allowlist, or does not exist | Not executed. `UNKNOWN_TOOL` is returned as an error result, and the step is recorded with outcome `rejected` |
| An MCP server is unreachable at start | Its tools are omitted. `unavailable_servers` is reported, and the model is told |
| A tool error (e.g. `ERP_UNAVAILABLE`) | Returned to the model as an `is_error` result carrying the code. The model must report the uncertainty |
| Anthropic returns `stop_reason: refusal` | Status `refused`. `max_tokens` → `truncated`. Any other unexpected stop reason → `provider_error` |
| Anthropic HTTP errors (after the SDK's 2 retries) | Status `provider_error`, with codes `LLM_RATE_LIMITED`, `LLM_UNAVAILABLE`, `LLM_AUTH`, `LLM_BAD_REQUEST`, `LLM_CONNECTION` |
| A budget is reached | Status `budget_exceeded`, and the answer says the run was cut short |
| Wall-clock limit | Status `timeout` |
| The scripted provider gets a question outside its scenarios | Status `unsupported`, with an honest message listing the supported scenarios |

## 9. Security considerations
- **Prompt injection:** the TUM-500 description carries an injection payload. Several controls hold even if the model follows it:
  - no write tools exist;
  - quote figures are computed in Python;
  - the asset-link tool is not exposed;
  - the servers enforce scopes;
  - the grounding check flags figures (such as `$0.01`) that appear only in untrusted text.

  A scripted **compromised-model** scenario tests all of these.
- **Secrets:** OAuth tokens, client secrets and presigned URLs never enter the model context, `agent_steps.arguments` or logs. Arguments are model-chosen business inputs, validated by the server schemas.
- **Data sent to Anthropic:** in `anthropic` mode, tool results (synthetic business data) and the question go to the Anthropic API. Documented in the threat model; `scripted` mode sends nothing.
- **Unbounded loops:** the run budgets, and the tool-result cap.
- **Cost abuse:** the cost budget is checked after every turn; unpriced models are charged at the most expensive known rate.

## 10. Acceptance criteria
| ID | Criterion |
|---|---|
| AC3-01 | The scripted provider answers the primary scenario end to end against the real compose stack. The answer contains the verdict, SKU, allocation, production days, freight per origin, totals, data freshness, assumptions and an offer to draft a PO. A quote row exists with a matching digest |
| AC3-02 | Quote domain unit tests cover each verdict and reason, the carton/weight maths, service selection, deadline maths with weekends and holidays, Decimal totals and evidence consistency (SKU and quantity mismatches are rejected) |
| AC3-03 | The orchestrator's loop unit tests cover: parallel tool calls returned in one message, in order; unknown tool rejected; tool error passed through; each budget stops the run; refusal / max_tokens / timeout statuses |
| AC3-04 | The Anthropic provider sends the documented request shape (model, adaptive thinking, effort, sorted tools, cache control, fallbacks beta) and echoes the assistant `content` unchanged. Verified against a mocked transport |
| AC3-05 | Cost estimation is correct per pricing row, including cache tokens and per-attempt fallback iterations. An unknown model is charged conservatively and flagged |
| AC3-06 | The compromised-model scenario: hidden or non-existent tools are rejected, the run cannot produce a quote with model-supplied figures, and the injected price is flagged as ungrounded |
| AC3-07 | The `promoops-agent` client can obtain each read scope and nothing else, and each token is accepted only by its own MCP server (E2E) |
| AC3-08 | MCP `tool_invocations` rows produced during a run carry the run ID as their correlation ID (E2E) |

## 11. Testing strategy
- **Unit:** pricing, budget, grounding, the quote domain, the scripted provider, the orchestrator with a fake toolbox, and the Anthropic provider over a mock transport.
- **Contract:** the toolbox against the real catalog-mcp (discovery, namespacing, allowlist, error mapping, correlation header).
- **E2E:** the scripted scenarios against compose with real Keycloak tokens, and DB assertions.
- **Live:** one opt-in, paid `live_llm` test of the primary scenario on Claude, run only with approval.

## 12. Operational considerations
- **Logs:** one structured log line per step (`agent_step`), keyed by run ID; no prompts, arguments or answers in logs. The DB engine hides bound parameters in errors (review R3-07).
- **Ad hoc analysis:** the `agent_runs` and `agent_steps` tables.
- **Configuration:**
  - `PROMOOPS_AGENT_*` settings;
  - Anthropic credentials resolved by the SDK (`ANTHROPIC_API_KEY` or an `ant auth login` profile). They are never stored in `.env.example`.

## 13. Trade-offs
- **Manual loop instead of the SDK tool runner or Managed Agents:**
  - **Why not Managed Agents:** the MCP servers are local, and the hosted platform could not reach them.
  - **Why not the tool runner:** per-call audit, budgets, an allowlist and (Phase 4) approval gates need control over every step; the tool runner is also beta.
- **Workflow tool instead of model-composed quotes:** this makes the agent less "free-form" for this question. It is the point: figures are code-owned. The model still chooses when to quote, can explore with the individual tools, and explains the result.
- **Grounding check:** a heuristic. It can miss paraphrased figures, and it flags harmless small figures only above a threshold.
- **No API endpoint yet:** the chat UI and the user-delegated flow (Phases 4–5) will add one.
