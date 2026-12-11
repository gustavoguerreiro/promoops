"""Synthetic demo users (spec 4a/4b). Their Keycloak IDs are fixed in the realm file so database rows that
reference a person (customer assignments) are stable across fresh installs. Not real people."""

import uuid

_NS = uuid.UUID("5f0c7a52-6f1d-4c36-9d4e-7d1e3b8a2c10")


def demo_user_id(username: str) -> str:
    return str(uuid.uuid5(_NS, username))


DEMO_USERS = ("rita.rep", "sam.support", "will.warehouse", "olivia.ops", "otto.ops", "andy.auditor")

# (username, customer_number, customer_name): who may draft POs for which ERP customer (spec 4b).
CUSTOMER_ASSIGNMENTS = (
    ("rita.rep", "C1001", "BLUE HARBOR MARKETING"),
    ("rita.rep", "C1002", "SUMMIT TECH CONFERENCE"),
    # ERP simulator fault fixtures (spec 4c): credit-hold rejection and commit-then-hang.
    ("rita.rep", "C1008", "TEST CREDIT HOLD ACCOUNT"),
    ("rita.rep", "C1009", "TEST SLOW NETWORK ACCOUNT"),
    ("olivia.ops", "C1001", "BLUE HARBOR MARKETING"),
    ("olivia.ops", "C1002", "SUMMIT TECH CONFERENCE"),
    ("olivia.ops", "C1003", "RIVERBEND SCHOOL DISTRICT"),
    # A second manager, so a manager's own requests can still be decided by someone (review R4b-10).
    ("otto.ops", "C1001", "BLUE HARBOR MARKETING"),
    ("otto.ops", "C1003", "RIVERBEND SCHOOL DISTRICT"),
)
