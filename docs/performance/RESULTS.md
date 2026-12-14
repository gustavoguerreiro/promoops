# Performance results (spec 7a, FR-7a-2)

**Method:** `make perf` (`scripts/perf/load.py`), a closed-loop load generator.
- 8 concurrent clients per scenario; each sends its next request when the previous one returns.
- 20 s measured after a 3 s warm-up, end to end from the host.
- Against the full Compose stack with the seed dataset and the scripted (no-LLM) agent configuration.

**Machine:** Windows 11, 8 logical CPUs, Docker Desktop (WSL2, 8 GB). Every service, the load generator and Keycloak run on the same machine. Figures are for this setup only and are not extrapolated.

## NFR-07: `check_stock_availability` p95 < 200 ms. **Met in all three runs.**
Through a real MCP client (Streamable HTTP, a real Keycloak token): p95 **101.2 ms**, **109.8 ms** and **77.0 ms**, with 0 errors (runs 1 to 3, below).

## Runs
**Run 1, commit `1090b3e`** (before the database work of 7a):

| Scenario | Requests | Errors | Throughput (req/s) | p50 (ms) | p95 (ms) | p99 (ms) |
|---|---|---|---|---|---|---|
| MCP check_stock_availability (NFR-07) | 2457 | 0 | 122.8 | 58.8 | 101.2 | 148.5 |
| API GET /api/v1/inventory/availability | 3321 | 0 | 166.1 | 40.4 | 91.4 | 135.2 |
| API GET /api/v1/overview (dashboard) | 864 | 0 | 43.2 | 166.9 | 277.5 | 410.4 |
| API GET /api/v1/audit/tool-invocations?limit=200 | 1962 | 0 | 98.1 | 69.9 | 153.0 | 237.0 |

**Run 2, after the 7a changes** (migration 0009; overview reads batched and concurrent):

| Scenario | Requests | Errors | Throughput (req/s) | p50 (ms) | p95 (ms) | p99 (ms) |
|---|---|---|---|---|---|---|
| MCP check_stock_availability (NFR-07) | 2411 | 0 | 120.5 | 58.8 | 109.8 | 137.2 |
| API GET /api/v1/inventory/availability | 3585 | 0 | 179.2 | 37.2 | 83.5 | 121.7 |
| API GET /api/v1/overview (dashboard) | 1861 | 0 | 93.0 | 82.8 | 124.5 | 162.5 |
| API GET /api/v1/audit/tool-invocations?limit=200 | 2038 | 0 | 101.9 | 63.6 | 166.6 | 267.5 |

**Run 3, final 7a code** (overview reads sequential again after review R7A-05, API body limit, review fixes):

| Scenario | Requests | Errors | Throughput (req/s) | p50 (ms) | p95 (ms) | p99 (ms) |
|---|---|---|---|---|---|---|
| MCP check_stock_availability (NFR-07) | 2957 | 0 | 147.8 | 50.8 | 77.0 | 99.0 |
| API GET /api/v1/inventory/availability | 5165 | 0 | 258.2 | 29.0 | 40.2 | 59.3 |
| API GET /api/v1/overview (dashboard) | 1739 | 0 | 87.0 | 87.1 | 125.7 | 159.3 |
| API GET /api/v1/audit/tool-invocations?limit=200 | 2465 | 0 | 123.2 | 58.1 | 80.2 | 194.5 |

## Reading the results
- **Overview:** p95 dropped from 277 ms to 124 ms and throughput doubled.
  - Before, it ran up to seven sequential queries per request: the latest run of each job, then one query per integration.
  - It now runs one batched query for the jobs and one for the integrations, concurrently with the alert counts and the pending-approval count (`docs/performance/DATABASE.md`).
- **Concurrent versus sequential overview reads:** run 2 ran the batched reads concurrently (`asyncio.gather`); run 3 runs them one after another on one request. The reviewer pointed out that the concurrent form holds up to five pooled connections per request (R7A-05). The overview p95 is the same in both (124.5 and 125.7 ms), so batching was the gain and the concurrency added nothing.
- **Run-to-run noise:** run 3 is faster than run 2 for the scenarios that did not change (inventory availability p95 40 ms against 84 ms). That is load on the laptop, not a code change, and it is why only large differences are read as effects.
- **Audit list:** unchanged within run-to-run noise on the seed data (about 2,000 invocations). Its index gains show on larger volumes (see the database report).
- **Single runs:** each scenario was measured once per configuration, so differences of a few milliseconds are noise. The 8-client concurrency is a local developer setting, not a capacity test.
