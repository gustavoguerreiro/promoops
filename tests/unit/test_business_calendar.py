from datetime import date

import pytest

from promoops.logistics.calendar import BusinessCalendar

FRI, SAT, MON = date(2026, 12, 11), date(2026, 12, 12), date(2026, 12, 14)
XMAS = date(2026, 12, 25)  # a Friday
CAL = BusinessCalendar.with_holidays([XMAS])


def test_weekends_and_holidays_are_not_business_days() -> None:
    assert CAL.is_business_day(FRI) and not CAL.is_business_day(SAT) and not CAL.is_business_day(XMAS)


@pytest.mark.parametrize(
    ("start", "days", "expected"),
    [
        (FRI, 0, FRI),  # zero-day transit: same day
        (FRI, 1, MON),  # skips the weekend
        (date(2026, 12, 24), 1, date(2026, 12, 28)),  # Thu + 1 skips the Friday holiday and the weekend
        (MON, 5, date(2026, 12, 21)),
        (date(2026, 12, 22), 10, date(2027, 1, 6)),
    ],
)
def test_add_business_days(start: date, days: int, expected: date) -> None:
    assert CAL.add_business_days(start, days) == expected


def test_ship_date_rolls_forward() -> None:
    assert CAL.next_business_day_on_or_after(SAT) == MON
    assert CAL.next_business_day_on_or_after(XMAS) == date(2026, 12, 28)
    assert CAL.next_business_day_on_or_after(FRI) == FRI


@pytest.mark.parametrize(("start", "days"), [(SAT, 1), (FRI, -1), (FRI, 61)])
def test_invalid_inputs_rejected(start: date, days: int) -> None:
    with pytest.raises(ValueError, match=r"business day|range"):
        CAL.add_business_days(start, days)


def test_business_days_between_round_trips_add() -> None:
    for days in range(0, 25):
        assert CAL.business_days_between(MON, CAL.add_business_days(MON, days)) == days
    assert CAL.business_days_between(MON, FRI) == 0


def test_fully_blocked_calendar_fails_loudly() -> None:
    everything = BusinessCalendar.with_holidays(date.fromordinal(FRI.toordinal() + i) for i in range(400))
    with pytest.raises(ValueError, match="no business day"):
        everything.next_business_day_on_or_after(FRI)
