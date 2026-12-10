"""Base class for business and integration failures with stable, client-visible codes."""

from typing import ClassVar, Literal

AuditOutcome = Literal["tool_error", "upstream_error"]


class DomainError(Exception):
    code: ClassVar[str] = "DOMAIN_ERROR"
    # How the failure is classified in the audit trail: the caller's request vs. a dependency's fault.
    audit_outcome: ClassVar[AuditOutcome] = "tool_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class InvalidArgumentError(DomainError):
    """Caller input rejected by a tool's own validation (beyond what the input schema can express)."""

    code = "INVALID_ARGUMENT"
