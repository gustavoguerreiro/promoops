"""The init container's decision (spec 6b, review R6b-05): start only on the expected schema."""

import pytest

from promoops.db.wait_for_schema import expected_heads, known_revisions, schema_ok

HEADS, KNOWN = {"0008"}, {"0001", "0002", "0007", "0008"}


@pytest.mark.parametrize(
    ("current", "allow_newer", "expected"),
    [
        ({"0008"}, False, True),  # at head
        ({"0007"}, False, False),  # behind: the migration has not run yet
        ({"0007"}, True, False),  # behind is never ok, even when newer is allowed
        (set(), False, False),  # empty database
        (set(), True, False),
        ({"0009"}, False, False),  # migrated by a newer image (a rollback): blocked by default
        ({"0009"}, True, True),  # accepted only when expand/contract is declared
    ],
)
def test_schema_decision(current: set[str], allow_newer: bool, expected: bool) -> None:
    assert schema_ok(current, HEADS, KNOWN, allow_newer=allow_newer) is expected


def test_real_migrations_have_one_head_and_it_is_known() -> None:
    heads = expected_heads()
    assert len(heads) == 1 and heads <= known_revisions()
