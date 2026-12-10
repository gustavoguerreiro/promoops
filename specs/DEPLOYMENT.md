# Deployment Specification

## Local (Phase 1, implemented)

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

There is one application image (`Dockerfile`) with one entrypoint per service. That is justified because all services share the `promoops` package. Separate images per service can be introduced when the dependency footprints diverge (e.g. the SOAP simulator) — see ADR-0001.

Keycloak runs with `KC_HOSTNAME=http://localhost:8180`, so the token `iss` is stable whether a token is requested from the host or from inside the network. Services fetch the JWKS over the internal network (`http://keycloak:8080/...`), configured separately from the issuer.

## Kubernetes, GitOps, AWS (Phase 6, planned)

- Helm chart `infrastructure/helm/promoops`, with one Deployment per service.
- Every Deployment gets probes, resource requests/limits and a restricted `securityContext` (non-root, read-only root FS, dropped capabilities).
- NetworkPolicies default deny.
- Migrations run as a Job (Argo CD PreSync hook).
- Argo CD Applications per environment (`dev`, `staging`), with image digests pinned in environment values files. Promotion happens by PR.
- Terraform: VPC, EKS, ECR, RDS PostgreSQL, ElastiCache, S3, Secrets Manager plus External Secrets Operator, IRSA/Pod Identity roles.
- Terraform is validated (`fmt`, `validate`) only. It is **never applied** by this project without explicit approval.
