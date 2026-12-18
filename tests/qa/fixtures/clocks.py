from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

CLUB_TIME_ZONE = "Asia/Yekaterinburg"
CLUB_TZ = ZoneInfo(CLUB_TIME_ZONE)
ONE_MICROSECOND = timedelta(microseconds=1)


def start_of_local_day(day: date, tz: ZoneInfo = CLUB_TZ) -> datetime:
    """Return 00:00:00 of the given local calendar day."""

    return datetime.combine(day, time.min, tzinfo=tz)


def end_of_local_day(day: date, tz: ZoneInfo = CLUB_TZ) -> datetime:
    """Return 23:59:59.999999 of the given local calendar day."""

    return datetime.combine(day, time.max, tzinfo=tz)


DAY_START = start_of_local_day(date(2026, 12, 17))
DAY_END = end_of_local_day(date(2026, 12, 17))
YEAR_END_LOCAL = datetime(2026, 12, 31, 23, 59, 59, 999999, tzinfo=CLUB_TZ)
NEW_YEAR_LOCAL = datetime(2027, 1, 1, 0, 0, 0, 0, tzinfo=CLUB_TZ)
LEAP_DAY_BEFORE_LOCAL = datetime(2028, 2, 28, 23, 59, 59, 999999, tzinfo=CLUB_TZ)
LEAP_DAY_START_LOCAL = datetime(2028, 2, 29, 0, 0, 0, 0, tzinfo=CLUB_TZ)
LEAP_DAY_END_LOCAL = datetime(2028, 2, 29, 23, 59, 59, 999999, tzinfo=CLUB_TZ)
MARCH_START_LOCAL = datetime(2028, 3, 1, 0, 0, 0, 0, tzinfo=CLUB_TZ)


@dataclass(slots=True)
class ManagedClock:
    """Deterministic clock in the club time zone (Asia/Yekaterinburg)."""

    instant: datetime = field(default_factory=lambda: DAY_START)
    tz: ZoneInfo = field(default_factory=lambda: CLUB_TZ)

    def __post_init__(self) -> None:
        if self.instant.tzinfo is None or self.instant.utcoffset() is None:
            raise ValueError("ManagedClock requires a timezone-aware instant.")
        self.instant = self.instant.astimezone(self.tz)

    def now(self) -> datetime:
        return self.instant

    def utc_now(self) -> datetime:
        return self.instant.astimezone(UTC)

    def local_date(self) -> date:
        return self.instant.astimezone(self.tz).date()

    def set(self, instant: datetime) -> datetime:
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise ValueError("ManagedClock.set requires a timezone-aware instant.")
        self.instant = instant.astimezone(self.tz)
        return self.instant

    def set_local(self, local_instant: datetime) -> datetime:
        if local_instant.tzinfo is None:
            local_instant = local_instant.replace(tzinfo=self.tz)
        return self.set(local_instant)

    def advance(self, delta: timedelta) -> datetime:
        if delta < timedelta(0):
            raise ValueError("ManagedClock only advances forward.")
        self.instant += delta
        return self.instant

    def patch(self, monkeypatch: pytest.MonkeyPatch, *targets: str) -> None:
        """Patch ``now`` callables, defaulting to Django's utility clock."""

        for target in targets or ("django.utils.timezone.now",):
            monkeypatch.setattr(target, self.now)
