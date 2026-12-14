# Database optimization (spec 7a, FR-7a-3)

**Method:**
- A scratch database (`promoops_perf`), migrated with Alembic, filled with append-only synthetic volume by `scripts/perf/db_volume.sql`: 200k tool invocations, 50k job runs, 25k integration checks, 5k alerts. That is months of the local platform's write rate.
- The dashboard and audit queries (`scripts/perf/db_queries.sql`) run under `EXPLAIN (ANALYZE, BUFFERS)` before and after.
- PostgreSQL 17 in the Compose stack, on the machine described in `RESULTS.md`.
- **Rule:** an index is added only when a plan shows the problem. Queries already served by an index got nothing.

| Query | Before | After | Change |
|---|---|---|---|
| Q1 audit: authorization failures, newest first | 16.5 ms: backward scan on `occurred_at` discarding 99,800 rows | 0.9 ms | index `(outcome, occurred_at)` |
| Q2 audit: one correlation ID | 19.8 ms: parallel sequential scan of 200k rows | 0.2 ms | index `(correlation_id)` |
| Q3 audit: one tool and outcome | 16.3 ms: parallel sequential scan | 5.0 ms | index `(tool_name, occurred_at)` |
| Q4 overview: open alerts | 0.18 ms (status index) | 0.28 ms | none (already indexed) |
| Q5 latest run of one job | 0.04 ms | 0.15 ms | none (already indexed) |
| Q6/Q8 integrations: latest checks of each | 5.1 ms `DISTINCT` over the whole history, plus one query per integration | **1.06 ms** in one query | rewritten as a loose index scan (recursive CTE) over `(integration, checked_at)` |
| Q7 latest run of each job (overview) | 5 sequential queries | 0.06 ms in one query | `LATERAL` per job name over `(job_name, started_at)` |

**Migration:** `0009_audit_indexes`.

**A first attempt that measured worse:** for Q8, a window function over the last 7 days took **25.9 ms**, because checks run every minute and a 7-day window still holds tens of thousands of rows. It was replaced by the loose index scan before anything was committed. The cost of the final query follows the number of integrations, not the length of the history.

**Still open:** the history tables have no retention (KNOWN_LIMITATIONS). With the indexes above, the measured reads stay fast at this volume, but storage grows without bound.

Reproduce:
```bash
docker compose exec -T postgres psql -U promoops -d promoops -c "CREATE DATABASE promoops_perf"
docker compose run --rm --no-deps -e PROMOOPS_DATABASE_URL=postgresql+asyncpg://promoops:<POSTGRES_PASSWORD>@postgres:5432/promoops_perf migrate alembic upgrade head
docker compose exec -T postgres psql -U promoops -d promoops_perf -q < scripts/perf/db_volume.sql
docker compose exec -T postgres psql -U promoops -d promoops_perf < scripts/perf/db_queries.sql
```
