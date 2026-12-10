# Job Description Analysis — AI Software Engineer (HIT Promotional Products, AI Team)

- Source: `HIT Promo.pdf`, provided locally by the candidate. It is kept **outside** this repository (one directory above the repo root) and is not redistributed.
- Analysed: 2026-12-10
- Method: every sentence of the posting was read and classified. The IDs below (`R-xx`, `B-xx`, `D-xx`, `P-xx`) are used in [`../requirements-traceability-matrix.md`](../requirements-traceability-matrix.md).

## 1. What the role actually is

The team uses AI agents every day, and those agents need **safe access to business systems**. The core deliverable is MCP servers: tool and schema design, authentication, and tests. Backend APIs, background jobs, containerisation and Kubernetes delivery support that work. Integrations cover SQL, a legacy ERP, REST, SOAP, GraphQL and cloud storage.

The posting values **working demos over slides** and **review of all code before production**. It explicitly expects engineers to delegate work to AI coding agents and inspect the output critically.

This analysis shapes the project in three ways:

1. MCP is the centrepiece, not a wrapper. Tool design, schema validation and auth are where the depth goes.
2. "Safe access" means authorization must be enforced at the server boundary. Hoping the LLM behaves is not enough.
3. The hiring process includes a 2–3 hour take-home ("build an MCP server with one tool") and a live session where the candidate explains and modifies that code. Phase 1 of this project rehearses exactly that shape: one MCP server, one well-designed tool, real auth, real tests.

## 2. Classified requirements

### 2.1 Job responsibilities

| ID | Responsibility (paraphrased) |
|---|---|
| R-01 | Build new MCP servers end to end: tools, schemas, authentication, tests |
| R-02 | Containerise each service; deploy to Kubernetes through CI/CD |
| R-03 | Maintain existing MCP servers; update them when the MCP standard changes |
| R-04 | Write backend APIs and background jobs that serve many web/mobile apps |
| R-05 | Connect data sources safely and quickly: SQL, legacy ERP, REST, SOAP, GraphQL, cloud storage |
| R-06 | Write a specification before writing code |
| R-07 | Delegate tasks to AI coding agents; examine their code carefully before accepting |

### 2.2 Basic qualifications

| ID | Qualification |
|---|---|
| B-01 | 3+ years professional Python |
| B-02 | Production use of a Python web framework |
| B-03 | HTTP APIs with authentication, validation, error handling and logging |
| B-04 | Good SQL; can read a schema someone else designed |
| B-05 | Containers, Git, pull requests, CI pipelines |
| B-06 | Automated tests for every change |
| B-07 | Used an LLM API; understands tool calls, prompts, tokens and cost |
| B-08 | Reads and writes technical English |

### 2.3 Desired qualifications

| ID | Qualification |
|---|---|
| D-01 | Built an MCP server or MCP client |
| D-02 | OAuth 2, SSO, JWT; secrets in a secure store |
| D-03 | Security mindset; controls which actions an AI agent may take |
| D-04 | Kubernetes and GitOps deployment |
| D-05 | Legacy ERP or mainframe integration |
| D-06 | A major cloud platform (Azure, AWS or GCP) |
| D-07 | Task queues, caches, async Python |
| D-08 | Simple internal tools with a modern frontend framework |
| D-09 | Chat bot, CRM integration or voice AI feature |
| D-10 | Uses AI coding agents daily |
| D-11 | Distribution, manufacturing or warehouse domain experience |

### 2.4 Engineering practices (from "How we work" and the responsibilities)

| ID | Practice |
|---|---|
| P-01 | Small team, works quickly: favour small, complete, demonstrable increments |
| P-02 | Show a working demo, not slides |
| P-03 | Test and review all code before production |
| P-04 | Spec before code (same as R-06) |

### 2.5 Security expectations

These are implied by R-01, R-05, D-02 and D-03:
- Authenticated MCP servers.
- Least-privilege agent capabilities: "controls which actions an AI agent can do".
- Secrets kept in a secure store.
- "Safe" data-source access, which means no arbitrary query surfaces.

### 2.6 Deployment expectations

From R-02 and D-04: containers, Kubernetes, CI/CD, GitOps, and one major cloud. This project uses AWS (D-06).

### 2.7 Business domain expectations

From D-11 and the company's industry: distribution, manufacturing and warehouse operations. That covers inventory, production, decoration, order status and shipment. See [`business-domain.md`](business-domain.md).

### 2.8 Hiring process expectations

| Step | Implication for this project |
|---|---|
| Public code link, with a statement of **which parts are the candidate's own work** | The candidate states this in the application itself |
| Five-sentence answer: "an integration that failed and how you repaired it" | `docs/interview/FAILURES_AND_FIXES.md` records **real** defects found in this project. The candidate's answer must come from their own experience; this repo is study material, not a script |
| 30-min video call | — |
| Take-home: MCP server with one tool (2–3 h) | Phase 1 is shaped as a rehearsal. The official task's rules take precedence over anything here |
| Live session: explain and modify the take-home | `docs/interview/` contains hands-on modification exercises (Phase 7) |
| Identity and reference verification | Nothing in this repo may overstate the candidate's experience |

## 3. Observations that drive design decisions

- **"Update them when the MCP standard changes"** (R-03) is unusually specific. The MCP spec moved from 2025-11-25 to 2026-07-28, which removed protocol sessions and the initialize handshake, and the Python SDK went from 1.x (`FastMCP`) to 2.x (`MCPServer`). A compatibility policy and protocol-version contract tests are therefore core deliverables, not extras. See [`../mcp/compatibility-policy.md`](../mcp/compatibility-policy.md).
- **"Examine their code carefully before you accept it"** (R-07) means review evidence must be real and traceable: `docs/reviews/`.
- **Legacy ERP + SOAP** (R-05, D-05): HIT publicly exposes PromoStandards SOAP services (see [`hit-promotional-products.md`](hit-promotional-products.md)). A SOAP-based simulated ERP is therefore well-grounded in the domain, not an arbitrary choice.
- The posting never mentions a specific LLM vendor. Anthropic is used here as the primary provider. A deterministic fake provider makes every critical property testable without paid API access.
