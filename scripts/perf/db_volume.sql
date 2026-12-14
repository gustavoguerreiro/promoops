-- Synthetic append-only volume for query planning (spec 7a, FR-7a-3). Run only against the scratch database
-- promoops_perf, never the application database. Roughly six months of the local platform's write rate.
INSERT INTO tool_invocations (id, occurred_at, server_name, tool_name, subject, client_id, outcome, error_code,
                              duration_ms, correlation_id, arguments)
SELECT gen_random_uuid(),
       now() - (g * interval '75 seconds'),
       (ARRAY['promoops-inventory','promoops-orders','promoops-logistics','promoops-catalog'])[1 + g % 4],
       (ARRAY['check_stock_availability','get_order_status','calculate_shipping_cost','search_products',
              'price_product','get_product_details','estimate_delivery_date','list_delayed_orders'])[1 + g % 8],
       'user:' || md5((g % 40)::text), 'promoops-agent',
       CASE WHEN g % 500 = 0 THEN 'forbidden' WHEN g % 97 = 0 THEN 'upstream_error'
            WHEN g % 41 = 0 THEN 'tool_error' ELSE 'success' END,
       CASE WHEN g % 500 = 0 THEN 'FORBIDDEN' ELSE NULL END,
       5 + g % 300, md5(g::text), '{}'::jsonb
FROM generate_series(1, 200000) AS g;

INSERT INTO job_executions (id, job_name, task_id, status, started_at, finished_at, duration_ms, error_code, summary)
SELECT gen_random_uuid(),
       (ARRAY['monitor_inventory','monitor_orders','monitor_shipments','check_integrations','reconcile_executions'])[1 + g % 5],
       md5(g::text), CASE WHEN g % 50 = 0 THEN 'FAILED' ELSE 'SUCCEEDED' END,
       now() - (g * interval '60 seconds'), now() - (g * interval '60 seconds') + interval '1 second', 100,
       NULL, '{}'::jsonb
FROM generate_series(1, 50000) AS g;

INSERT INTO integration_checks (id, integration, status, latency_ms, error_code, checked_at, last_success_at)
SELECT gen_random_uuid(),
       (ARRAY['legacy_erp','carrier_api','catalog_graphql','object_storage','identity_provider'])[1 + g % 5],
       CASE WHEN g % 200 = 0 THEN 'DOWN' ELSE 'UP' END, 20 + g % 80, NULL,
       now() - ((g / 5) * interval '60 seconds'), now() - ((g / 5) * interval '60 seconds')
FROM generate_series(1, 25000) AS g;

INSERT INTO operational_alerts (id, kind, severity, dedupe_key, subject, message, details, status, source_job,
                                first_seen_at, last_seen_at, resolved_at)
SELECT gen_random_uuid(),
       (ARRAY['LOW_STOCK','ORDER_DELAYED','SHIPMENT_EXCEPTION','INTEGRATION_DOWN','ORDER_AT_RISK'])[1 + g % 5],
       'WARNING', 'PERF:' || g, 'subject ' || g, 'synthetic', '{}'::jsonb,
       CASE WHEN g % 100 = 0 THEN 'OPEN' ELSE 'RESOLVED' END, 'monitor_orders',
       now() - (g * interval '30 minutes'), now() - (g * interval '29 minutes'),
       CASE WHEN g % 100 = 0 THEN NULL ELSE now() - (g * interval '28 minutes') END
FROM generate_series(1, 5000) AS g;
ANALYZE;
