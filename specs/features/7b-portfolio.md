# Feature 7b: portfolio material (README, demo, interview)

Status: Locally verified, Independently reviewed.

## Goal
An engineer who has never seen the repository can understand what PromoOps does, run it and verify its main claims without reading the code. Every statement in this material must match the code and recorded results.

## Requirements
- **FR-7b-1 README.** `README.md` covers the items of the master prompt §35, except the AI-assistance disclosure, which the owner decided to leave out (2026-12-14). It includes the independent-project disclaimer, real screenshots and no invented metrics, badges or deployment URLs.
- **FR-7b-2 Screenshots.** `make screenshots` captures the dashboard from the running local stack into `docs/screenshots/` with Playwright, using the synthetic users and seed data. It is a separate Playwright config, so `make test-web` never writes into `docs/`. Side effect: each run stores an agent run and a quote, drafts one purchase order and adds one pending approval request.
- **FR-7b-3 Demo material.** `docs/demo/DEMO_SCRIPT.md` (5-minute, 15-minute and deep-dive formats), `DEMO_SCENARIOS.md` and `EXPECTED_RESULTS.md`. Critical business and security properties are shown with the deterministic scripted provider, never with live LLM output.
- **FR-7b-4 Interview material.** `docs/interview/`: technical walkthrough, architecture, security and MCP questions, engineering trade-offs, failures and fixes, hands-on exercises. Answers cite files and tests that exist.
- **FR-7b-5 Review.** An independent review pass checks the material against the code and recorded results; findings are fixed or recorded in `docs/reviews/phase-7b-review.md`.

## Acceptance criteria
- **AC7b-01:** every command, file path, tool name, scope and number in the README and the demo and interview docs exists in the repository or in a recorded result.
- **AC7b-02:** `make screenshots` passes against `make up && make seed` and writes six PNG files.
- **AC7b-03:** no document claims a CI run, a deployment, a human review or a live-LLM result that did not happen.
- **AC7b-04:** `make lint` and the frontend lint are clean.
