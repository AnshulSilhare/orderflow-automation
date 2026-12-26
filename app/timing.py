"""Working hours: Monday to Saturday, 9:30 to 18:30, India time. Nights and Sundays are not counted.

The idea: turn a date and time into "working seconds since a fixed Monday". Then adding hours
or finding the hours between two times is plain adding and subtracting.
"""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

from app.models import StepLog

IST = timezone(timedelta(hours=5, minutes=30))
OPEN = time(9, 30)
DAY = 9 * 3600             # working seconds in one day
MONDAY = date(2024, 1, 1)  # any Monday before the first order

# Share of the time limit that is used
REMIND_AT = 0.75  # the owner gets a reminder
ESCALATE_AT = 1   # the Manager is told
TOP_AT = 2        # red at the top of the board


def now() -> datetime:
    return datetime.now(IST).replace(tzinfo=None, microsecond=0)


def _to_work(at: datetime) -> int:
    weeks, weekday = divmod((at.date() - MONDAY).days, 7)
    done = (weeks * 6 + min(weekday, 6)) * DAY
    if weekday == 6:  # Sunday
        return done
    today = int((at - datetime.combine(at.date(), OPEN)).total_seconds())
    return done + max(0, min(today, DAY))


def _from_work(seconds: int) -> datetime:
    days, rest = divmod(seconds, DAY)
    if rest == 0:  # exactly one full day: say 18:30, not 9:30 the next morning
        days, rest = days - 1, DAY
    weeks, weekday = divmod(days, 6)
    return datetime.combine(MONDAY + timedelta(days=weeks * 7 + weekday), OPEN) + timedelta(seconds=rest)


def add_hours(start: datetime, hours: float) -> datetime:
    """The time after this many working hours. Use a minus number to go back."""
    return _from_work(_to_work(start) + round(hours * 3600))


def hours_between(start: datetime, end: datetime) -> float:
    """Working hours from start to end. Below zero if end comes first."""
    return (_to_work(end) - _to_work(start)) / 3600


def end_of_day(day: date) -> datetime:
    return datetime.combine(day, OPEN) + timedelta(seconds=DAY)


def is_working_day(day: date) -> bool:
    return day.weekday() < 6


def first_open_day(at: datetime) -> date:
    """Today, or the next working day if today is a Sunday or already past 18:30."""
    day = at.date()
    while not is_working_day(day) or end_of_day(day) <= at:
        day += timedelta(days=1)
    return day


def hours_text(hours: float) -> str:
    minutes = round(abs(hours) * 60)
    if minutes == 0:
        return "under 1 min"
    h, m = divmod(minutes, 60)
    return " ".join(part for part in (f"{h} h" if h else "", f"{m} min" if m else "") if part)


def day_text(at) -> str:
    return f"{at.day} {at:%b}" if at else "no date yet"


def moment(at) -> str:
    return f"{day_text(at)}, {at:%H:%M}"


@dataclass
class Clock:
    """How one step stands against its time limit. Used by the pages and by the timed check."""
    log: StepLog
    at: datetime

    @property
    def taken(self) -> float:
        return hours_between(self.log.started_at, self.log.finished_at or self.at)

    @property
    def limit(self) -> float:
        return hours_between(self.log.started_at, self.log.due_at)

    @property
    def left(self) -> float:
        return self.limit - self.taken

    @property
    def share(self) -> float:
        return self.taken / self.limit if self.limit > 0 else 1

    @property
    def late(self) -> bool:
        """An open step is late from the moment the limit is reached. A step finished exactly then was in time."""
        return self.left < 0 or (self.left == 0 and not self.log.finished_at)

    @property
    def very_late(self) -> bool:
        return not self.log.finished_at and self.share >= TOP_AT

    @property
    def tone(self) -> str:
        """Red past the limit, amber from 75% of the time, green before that."""
        return "act" if self.late else "wait" if self.share >= REMIND_AT else "good"

    @property
    def text(self) -> str:
        if self.left == 0 and not self.log.finished_at:
            return "due now"  # also all night, if the step was due at 18:30
        return f"{hours_text(self.left)} {'late' if self.late else 'left'}"
