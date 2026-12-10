"""The company business-holiday calendar: one source for logistics-mcp and the agent (review R3-03).

US federal holidays of the fictional company, observed dates. Extend yearly; a table replaces this in
Phase 5. Both `Settings.business_holidays` and `AgentSettings.business_holidays` default to this list, so
the quote's deadline maths and the carrier delivery dates use the same calendar unless both are overridden.
"""

from datetime import date

DEFAULT_BUSINESS_HOLIDAYS: tuple[date, ...] = tuple(
    date.fromisoformat(d)
    for d in (
        "2026-12-25", "2027-01-01", "2027-01-18", "2027-02-15", "2027-05-31", "2027-06-18", "2027-07-05",
        "2027-09-06", "2027-10-11", "2027-11-11", "2027-11-25", "2027-12-24", "2027-12-31",
    )
)  # fmt: skip
