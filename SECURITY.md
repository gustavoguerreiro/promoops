# Security Policy

PromoOps is a portfolio project that runs **locally with synthetic data**. It is not a hosted service.

- **Reporting:** if you find a vulnerability in the code, open a GitHub issue without exploit details, or contact the maintainer through the profile linked from the repository. Please do not include real credentials or personal data.
- **Scope:** the code in this repository. Local-development defaults (Keycloak `start-dev`, HTTP on 127.0.0.1) are documented limitations, not vulnerabilities. See `docs/engineering-log/KNOWN_LIMITATIONS.md`.
- **Secrets:** none are committed. `make bootstrap` generates local-only secrets into a git-ignored `.env`.

Design and threat model: `specs/SECURITY.md`, `docs/security/`.
