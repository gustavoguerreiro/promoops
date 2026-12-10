# ADR-0001: Monorepo with one Python distribution and separately deployed processes

- Status: Accepted (2026-12-10). **Awaiting human confirmation.**
- Context: The target has 4–5 MCP servers, an API, an agent, workers and several simulators. Splitting into many packages or repos up front adds build, versioning and dependency overhead before any boundary has proven stable. The prompt asks for clear ownership without needless microservice complexity.

## Decision
- One Git repository.
- One Python distribution, `promoops` (in `src/promoops`), with bounded sub-packages: `inventory`, `security`, `audit`, `db`, `mcp_servers.<name>`, `api`.
- Each MCP server and the API runs as its **own process and container**, through separate entrypoints from a shared image.
- Integration **simulators** (Phase 2) live under `integrations/` as independent services with their own dependencies, because they stand in for external systems and must not import application code.

## Alternatives
- A uv workspace with many packages (`packages/domain`, `services/inventory-mcp`, …): better isolation, more ceremony. This is the planned migration path if dependency footprints diverge.
- Separate repos: rejected for a single-team portfolio.

## Consequences
- Cross-module imports are possible. They are kept honest by rules: MCP servers and the API may import services; services must never import transports.
- One image serves several processes, so the image contains code that some services do not need. This is acceptable now and revisited in Phase 6.
