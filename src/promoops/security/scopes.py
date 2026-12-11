"""Scope constants and checks. Scopes gate capabilities; ownership checks live in domain services."""

from collections.abc import Iterable

INVENTORY_READ = "inventory:read"
ORDERS_READ = "orders:read"
LOGISTICS_READ = "logistics:read"
CATALOG_READ = "catalog:read"
AGENT_RUN = "agent:run"  # API only: ask the agent as yourself (spec 4a)


class InsufficientScopeError(Exception):
    def __init__(self, missing: frozenset[str]) -> None:
        super().__init__(f"missing scopes: {' '.join(sorted(missing))}")
        self.missing = missing


def require_scopes(granted: Iterable[str], *required: str) -> None:
    missing = frozenset(required) - frozenset(granted)
    if missing:
        raise InsufficientScopeError(missing)
