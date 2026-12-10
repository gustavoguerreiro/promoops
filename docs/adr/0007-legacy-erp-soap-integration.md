# ADR-0007: Contract-first SOAP integration with a hand-written simulator and a hardened zeep adapter

- Status: Accepted (2026-12-10).
- Context: Phase 2 needs a realistic legacy ERP reached over SOAP. Python options on the server side: spyne (classic SOAP framework) or a hand-written endpoint. On the client side: zeep.

## Decision
1. **Contract first:** a single WSDL with an inline XSD (`contracts/legacy-erp/LegacyErpOrderService.wsdl`) is the source of truth. The simulator validates every request against that XSD. The adapter loads the same file locally.
2. **Simulator:** Starlette + lxml + asyncpg, hand-written, in its own workspace package (`integrations/legacy-erp`). It must not import `promoops`. Reason: spyne's last release was in 2022 and its classifiers stop at Python 3.10. A small, explicit SOAP endpoint is also easier to reason about and to fault-inject.
3. **Adapter:** zeep 4.3 `AsyncClient` with our own `httpx.AsyncClient` (timeouts) and `Settings(strict=True, forbid_dtd=True, forbid_entities=True, forbid_external=True, xml_huge_tree=False)`. zeep's defaults leave `forbid_dtd` and `forbid_external` **off**, so they are set explicitly and tested.
4. **WSDL is never fetched at runtime.** zeep loads WSDLs synchronously, and a remote WSDL is an untrusted, mutable input. The endpoint address is injected via `create_service`.
5. Retries live in our adapter (explicit policy), not in httpx or zeep.

## Alternatives
- spyne: unmaintained (see above).
- Hand-building SOAP envelopes on the client: loses WSDL-driven validation and typed serialization, which are exactly what a real integration would rely on.

## Consequences
- The simulator's SOAP layer is ~300 lines that we own and must test, including XXE handling.
- A WSDL change is a code change in both places, which is intentional (compatibility is reviewed).
