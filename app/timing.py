"""Working hours: Monday to Saturday, 9:30 to 18:30, India time. Nights and Sundays are not counted.

The idea: turn a date and time into "working seconds since a fixed Monday". Then adding hours
or finding the hours between two times is plain adding and subtracting.
"""
from datetime import date, datetime, time, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
OPEN = time(9, 30)
DAY = 9 * 3600             # working seconds in one day
MONDAY = date(2024, 1, 1)  # any Monday before the first order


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
