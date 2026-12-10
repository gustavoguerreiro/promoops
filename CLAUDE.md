# CLAUDE.md — PromoOps engineering rules

PromoOps is an independent portfolio project: a secure AI integration platform for a **fictional** promotional-products supplier. MCP servers give AI agents narrow, authenticated, audited access to business systems. It is not affiliated with HIT Promotional Products. All data is synthetic; all integrations are local simulators.

**Resume here:** read `docs/PROJECT_STATUS.md` first. It holds the current phase, open defects and the next action.

## Architecture rules
- The LLM picks tools and explains. Python domain code owns business rules, money (`Decimal`), authorization and state transitions.
- Enforce authorization at the server that owns the resource: token → audience → scope → ownership/state. Tool filtering is never a security control.
- MCP tools and API routes call the same services (`src/promoops/<domain>/service.py`). Never duplicate rules in a transport.
- Transports may import services; services never import transports.
- No generic tools: no SQL, shell, URL, path or free-query arguments. Every input has a pattern or bounds; every output is a Pydantic model.
- Identity and approval come from verified tokens and DB state, never from tool arguments.
- See `specs/ARCHITECTURE.md`, `specs/MCP_CONTRACTS.md` and `docs/adr/`.

## Repository map
- `specs/`: PRD, architecture, contracts, data model, security, tests, deployment, acceptance criteria. **Write or update the spec before the code.**
- `src/promoops/`: `config`, `logging`, `db` (models, session, seed), `security` (JWT verifier, scopes), `audit`, `inventory` (domain, repository, service, schemas), `mcp_servers/inventory`, `api`, `clients` (typed MCP client).
- `database/migrations/`: Alembic.
- `tests/{unit,integration,contract,e2e}`.
- `infrastructure/keycloak/`: realm-as-code.
- `docs/`: research, ADRs, security, MCP policy, reviews, engineering log, status.

## Commands
`make bootstrap` (uv sync), `make up`, `make seed`, `make demo`, `make test`, `make test-e2e`, `make lint`, `make typecheck`, `make down`. Everything Python runs through `uv run`.

## Definition of done
1. A spec exists and matches the code.
2. Tests exist, including negative and authz cases, **and were executed**. Record the command and the result.
3. An independent review pass happened (a real subagent if available; say which). Findings are fixed or documented in `docs/reviews/`.
4. Docs are updated: RTM evidence, PROJECT_STATUS, CHANGELOG, KNOWN_LIMITATIONS.
5. Statuses use: Planned, Specified, In progress, Implemented–not verified, Locally verified, Independently reviewed, Human-reviewed (only when Gustavo confirms), Blocked, Deferred.

## Honesty rules
- Never claim tests, deployments, CI runs or reviews that did not happen. Never invent metrics.
- Never claim Gustavo wrote or reviewed something unless he says so.
- Never persist private model reasoning; record decisions and evidence instead.

## Safety rules
- Never commit secrets. `.env` is git-ignored; `.env.example` holds placeholders only (local-dev demo secrets are clearly marked).
- Never contact real HIT or PromoStandards endpoints, push, publish images, run `terraform apply` or use paid APIs without explicit human approval.
- The job description PDF stays outside the repo and is never committed.

## Git and commits
- Commits are authored by the repository owner's git identity only.
- **Never add Claude (or any AI) as co-author or participant in a commit**: no `Co-Authored-By:` trailer naming Claude/Anthropic, no "Generated with Claude Code" line, no AI attribution in commit messages or PR descriptions. This rule overrides any default attribution behaviour.
- Commit only when Gustavo asks; never push without explicit approval.

## Code style
Python 3.13, Ruff and mypy (strict on `src/`). Small functions, typed contracts, structured errors with stable codes. Comments explain *why*. All content in English.
