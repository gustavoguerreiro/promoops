# Data Classification

All data in this project is **synthetic**.

The classification is defined as if the data were real, so that the handling rules can be exercised.

| Class | Examples | Handling |
|---|---|---|
| Secret | Client secrets, signing keys, DB passwords, LLM API keys, bearer tokens | Never logged, never in prompts or tool results, never committed. `.env` is git-ignored. AWS Secrets Manager / K8s Secrets in deployment |
| Confidential (customer) | Customer contacts, pricing agreements, order history | Customer-scoped access; data minimization in tool outputs; audit on access |
| Internal | Inventory levels, production capacity, costs, warehouse data | Authenticated + scoped access |
| Untrusted content | Product descriptions, ERP notes, user chat text, LLM output | Treated as data. Never interpreted as instructions by enforcement code. Rendered escaped in the UI |
| Public | Product names, catalog marketing text | No restriction |

## Logging rules

- Log: correlation ID, subject (`sub`), client ID, tool or route, outcome, latency, error code.
- Do not log: `Authorization` headers, token contents, full request bodies, customer PII beyond IDs.
- Tool arguments stored in `tool_invocations.arguments` are limited to schema fields, with strings truncated to 128 chars.
