-- The dashboard and audit queries, as SQLAlchemy issues them (src/promoops/dashboard/queries.py).
\echo '### Q1 audit: authorization failures, newest first'
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM tool_invocations WHERE outcome = 'forbidden' ORDER BY occurred_at DESC LIMIT 200;
\echo '### Q2 audit: one correlation ID'
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM tool_invocations WHERE correlation_id = md5('123456') ORDER BY occurred_at DESC LIMIT 200;
\echo '### Q3 audit: one tool, newest first'
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM tool_invocations WHERE tool_name = 'estimate_delivery_date' AND outcome = 'upstream_error' ORDER BY occurred_at DESC LIMIT 200;
\echo '### Q4 overview: open alerts of the visible kinds'
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM operational_alerts WHERE kind IN ('LOW_STOCK','ORDER_DELAYED','SHIPMENT_EXCEPTION','INTEGRATION_DOWN') AND status = 'OPEN' ORDER BY last_seen_at DESC LIMIT 10;
\echo '### Q5 overview: latest successful run of a job'
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM job_executions WHERE job_name = 'monitor_orders' AND status = 'SUCCEEDED' ORDER BY started_at DESC LIMIT 1;
\echo '### Q6 integrations: names, then the latest checks of each'
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT DISTINCT integration FROM integration_checks;
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM integration_checks WHERE integration = 'legacy_erp' ORDER BY checked_at DESC LIMIT 12;
\echo '### Q7 overview (new): latest run of each job, one LATERAL query'
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT j.* FROM unnest(CAST(ARRAY['monitor_inventory','monitor_orders','monitor_shipments','check_integrations','reconcile_executions'] AS text[])) AS n(name) CROSS JOIN LATERAL (SELECT * FROM job_executions j WHERE j.job_name = n.name ORDER BY j.started_at DESC LIMIT 1) j;
\echo '### Q8 integrations (new): loose index scan over (integration, checked_at), then the latest checks of each'
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF)
WITH RECURSIVE names AS (
  (SELECT integration FROM integration_checks ORDER BY integration LIMIT 1)
  UNION ALL
  SELECT (SELECT i.integration FROM integration_checks i WHERE i.integration > names.integration ORDER BY i.integration LIMIT 1)
  FROM names WHERE names.integration IS NOT NULL
)
SELECT c.* FROM names CROSS JOIN LATERAL (
  SELECT * FROM integration_checks c WHERE c.integration = names.integration ORDER BY c.checked_at DESC LIMIT 12
) c WHERE names.integration IS NOT NULL ORDER BY c.integration, c.checked_at DESC;
