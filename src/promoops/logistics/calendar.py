"""Business-day calendar for delivery promises (spec 2b, FR-2b-5). Pure, no I/O.

A business day is Monday-Friday and not a configured holiday. Carriers quote transit in business days;
the delivery *date* is always computed here, never trusted from the carrier or the LLM.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta

MAX_TRANSIT_DAYS = 60


@dataclass(frozen=True)
class BusinessCalendar:
    holidays: frozenset[date] = field(default_factory=frozenset)

    @classmethod
    def with_holidays(cls, holidays: Iterable[date]) -> "BusinessCalendar":
        return cls(frozenset(holidays))

    def is_business_day(self, day: date) -> bool:
        return day.weekday() < 5 and day not in self.holidays

    def next_business_day_on_or_after(self, day: date) -> date:
        for _ in range(366):
            if self.is_business_day(day):
                return day
            day += timedelta(days=1)
        raise ValueError("no business day within a year")  # misconfigured calendar

    def add_business_days(self, start: date, days: int) -> date:
        """`start` must be a business day; 0 days means delivery on the ship date."""
        if not 0 <= days <= MAX_TRANSIT_DAYS:
            raise ValueError("transit days out of range")
        if not self.is_business_day(start):
            raise ValueError("start must be a business day")
        current, remaining = start, days
        while remaining:
            current += timedelta(days=1)
            if self.is_business_day(current):
                remaining -= 1
        return current

    def business_days_between(self, start: date, end: date) -> int:
        """Business days after `start` up to and including `end` (0 if end <= start)."""
        count, current = 0, start
        while current < end:
            current += timedelta(days=1)
            if self.is_business_day(current):
                count += 1
        return count
