# ADR-0006: Thin LLM provider interface with Anthropic and a deterministic fake

- Status: **Proposed** (implementation in Phase 3).

## Decision (proposed)
- A single `LLMProvider` protocol: `async complete(messages, tools, budget) -> ModelTurn`, which returns text and/or tool calls plus usage.
- Two implementations: `AnthropicProvider` (official SDK, model set by configuration) and `ScriptedProvider`. The scripted provider is deterministic and replays a scenario script of tool calls. It is clearly labelled "simulated" in the API and UI, and is never presented as an LLM.
- Mode selection is explicit (`PROMOOPS_LLM_MODE=anthropic|scripted`). `anthropic` mode without an API key fails at startup. There is **no silent fallback**.
- Cost is computed from a versioned pricing table with an effective date, and labelled "estimated".
