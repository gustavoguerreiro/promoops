# Deployment Specification

## Local (Phases 1–6a, implemented)

`docker compose` services:

| Service | Image | Host port | Purpose |
|---|---|---|---|
| postgres | postgres:17-alpine | 5433 | Application DB |
| keycloak | quay.io/keycloak/keycloak:26.x (pinned in compose) | 8180 | OIDC provider; realm imported from `infrastructure/keycloak/promoops-realm.json` |
| migrate | promoops image | — | One-shot `alembic upgrade head` |
| inventory-mcp | promoops image | 8101 | MCP server (Streamable HTTP) |
| orders-mcp | promoops image | 8102 | MCP server; calls the ERP with its own service credential |
| legacy-erp | promoops-legacy-erp image (`integrations/legacy-erp/Dockerfile`) | 8201 | Simulated SOAP ERP (exposed on the host only to inspect the WSDL) |
| erp-db | postgres:17-alpine | — (internal only) | Legacy ERP database; the application never connects to it |
| logistics-mcp | promoops image | 8103 | MCP server; calls the carrier with its own API key |
| carrier-sim | promoops-carrier-sim image (`integrations/carrier-api/Dockerfile`) | 8202 | Simulated carrier REST API (OpenAPI at `/openapi.json`) |
| catalog-mcp | promoops image | 8104 | MCP server; calls the catalog with its own API key |
| catalog-sim | promoops-catalog-sim image (`integrations/catalog-graphql/Dockerfile`) | 8203 | Simulated GraphQL catalog (introspection off; depth, alias and token limits) |
| object-storage | chrislusf/seaweedfs:4.57 | 8333 | S3 API for product assets (ADR-0008); identities rendered from generated secrets at start; app identity is read-only |
| storage-seed (profile `tools`) | promoops image | — | One-shot upload of synthetic assets with the admin identity (`make seed`) |
| api | promoops image | 8000 | FastAPI |
| redis | redis:7.4-alpine | — | Celery broker, job locks, dashboard cache (Phase 5; `noeviction`) |
| worker / beat | promoops image | — | Celery background jobs and their schedule (Phase 5); worker metrics are multiprocess |
| web | promoops-web image (`web/Dockerfile`) | 5180 | Operations dashboard: static build behind unprivileged nginx with a strict CSP (Phase 6a) |
| prometheus (profile `observability`) | prom/prometheus:v3.17.0 | 9090 | Scrapes every Python service's internal `:9464/metrics` |
| jaeger (profile `observability`) | jaegertracing/jaeger:2.23.0 | 16686 | OTLP receiver (4318, internal) and trace UI; in-memory |
| grafana (profile `observability`) | grafana/grafana:13.3.3 | 3000 | Provisioned Prometheus/Jaeger datasources and the "PromoOps operations" dashboard; login required |

Every host port binds to 127.0.0.1. `/metrics` (port 9464) is never published to the host. Tracing is off unless the stack is started with `make obs-up` (`PROMOOPS_TRACING=true`).

There is one application image (`Dockerfile`) with one entrypoint per service. That is justified because all services share the `promoops` package. Separate images per service can be introduced when the dependency footprints diverge (e.g. the SOAP simulator) — see ADR-0001.

Keycloak runs with `KC_HOSTNAME=http://localhost:8180`, so the token `iss` is stable whether a token is requested from the host or from inside the network. Services fetch the JWKS over the internal network (`http://keycloak:8080/...`), configured separately from the issuer.

## Kubernetes, GitOps, AWS (Phase 6b implemented on Kind; AWS in 6c)

Implemented: see `specs/features/6b-kubernetes-gitops.md` and `infrastructure/helm/promoops/README.md`. The plan below is kept for its AWS parts.


- Helm chart `infrastructure/helm/promoops`, with one Deployment per service.
- Every Deployment gets probes, resource requests/limits and a restricted `securityContext` (non-root, read-only root FS, dropped capabilities).
- NetworkPolicies default deny.
- Migrations run as a Job (Argo CD PreSync hook).
- Argo CD Applications per environment (`dev`, `staging`), with image digests pinned in environment values files. Promotion happens by PR.
- Terraform: VPC, EKS, ECR, RDS PostgreSQL, ElastiCache, S3, Secrets Manager plus External Secrets Operator, IRSA/Pod Identity roles.
- Terraform is validated (`fmt`, `validate`) only. It is **never applied** by this project without explicit approval.
