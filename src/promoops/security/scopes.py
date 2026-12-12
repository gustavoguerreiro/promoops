"""Scope constants and checks. Scopes gate capabilities; ownership checks live in domain services."""

from collections.abc import Iterable

INVENTORY_READ = "inventory:read"
ORDERS_READ = "orders:read"
LOGISTICS_READ = "logistics:read"
CATALOG_READ = "catalog:read"
AGENT_RUN = "agent:run"  # API only: ask the agent as yourself (spec 4a)
ORDERS_DRAFT = "orders:draft"  # orders-mcp: draft a PO from your own quote (spec 4b)
ORDERS_REQUEST_APPROVAL = "orders:request_approval"  # orders-mcp: submit your draft (spec 4b)
ORDERS_EXECUTE = "orders:execute"  # orders-mcp: send your *approved* PO to the ERP (spec 4c)
AUDIT_READ = "audit:read"  # API only: audit trail and LLM usage (spec 5)
ORDERS_APPROVE = "orders:approve"  # API only, humans only: decide on approval requests (spec 4b)


class InsufficientScopeError(Exception):
    def __init__(self, missing: frozenset[str]) -> None:
        super().__init__(f"missing scopes: {' '.join(sorted(missing))}")
        self.missing = missing


def require_scopes(granted: Iterable[str], *required: str) -> None:
    missing = frozenset(required) - frozenset(granted)
    if missing:
        raise InsufficientScopeError(missing)
