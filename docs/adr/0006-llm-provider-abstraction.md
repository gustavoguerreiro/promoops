# ADR-0006: Thin LLM provider interface with Anthropic and a deterministic fake

- Status: **Accepted** (implemented in Phase 3, 2026-12-10; spec `specs/features/3-agent-orchestration.md`). Revised from the Phase 0 proposal: see "Revision".

## Decision
- **The interface.** An `LLMProvider` protocol opens a **session** that owns the transcript. The orchestrator sends user text or tool results and gets back a provider-neutral `ModelTurn`: text, tool calls, a stop reason and per-attempt usage.
- **Two implementations:**
  - `AnthropicProvider`: the official `anthropic` SDK. Model, effort and refusal fallbacks are set by configuration; the default model is `claude-opus-5-5`.
  - `ScriptedProvider`: deterministic. It recognises a few scenarios and makes the tool calls a well-behaved model would make, reading each result before the next call. It is labelled "simulated, no LLM" in every output and record (`agent_runs.mode = 'scripted'`), and is never presented as an LLM.
- **Mode selection is explicit** (`PROMOOPS_AGENT_LLM_MODE=anthropic|scripted`, default `scripted`). In `anthropic` mode, startup calls the Models API (no tokens billed) and stops if credentials or the model are not usable. There is **no silent fallback** between modes.
- **Cost:** computed from a versioned pricing table with an effective date (`anthropic-2026-11-03`), always labelled "estimated", and priced **per attempt**, because a refusal fallback can bill another model. An unpriced model is charged at the most expensive known rate and flagged.
- **The loop** is a manual tool-use loop in our process, not the SDK tool runner or Managed Agents:
  - the MCP servers are local and unreachable from a hosted platform;
  - every call needs our allowlist, budgets and audit, and, from Phase 4, approval gates.

## Revision (Phase 3)
The proposal had a stateless `complete(messages, tools, budget)`. Current Claude models bind thinking blocks to the conversation (preserved thinking): each assistant turn's content must be echoed back **unchanged**, including thinking and fallback blocks.
- **Problem with the proposal:** a neutral message list would have lost or altered those blocks.
- **Revised design:** the provider session keeps the provider's native transcript (append-only), and the orchestrator never sees the wire format.

## Consequences
- Every test except one runs offline with the scripted provider, at no cost. One opt-in `live_llm` test exercises Claude and needs human approval, because it is paid.
- Adding a provider means implementing one session class. Business rules and figures do not depend on the provider: they live in the quote workflow (spec 3 §5).
