"""When a scheduled delivery runs next, in the time zone of the schedule."""

import calendar
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from ..db import utcnow
from ..errors import Invalid
from ..models import Schedule


def next_run(schedule: Schedule, after: datetime | None = None) -> datetime:
    zone = ZoneInfo(schedule.timezone)
    now = (after or utcnow()).astimezone(zone)
    try:
        hour, minute = (int(part) for part in schedule.at_time.split(":"))
        moment = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    except ValueError as error:
        raise Invalid("Use a time such as 07:00", field="at_time") from error
    if schedule.frequency == "daily":
        while moment <= now:
            moment += timedelta(days=1)
    elif schedule.frequency == "weekly":
        moment += timedelta(days=(schedule.weekday - moment.weekday()) % 7)
        if moment <= now:
            moment += timedelta(days=7)
    elif schedule.frequency == "monthly":
        moment = _on_day(moment, schedule.day_of_month)
        if moment <= now:
            moment = _on_day((moment.replace(day=1) + timedelta(days=32)).replace(day=1), schedule.day_of_month)
    else:
        raise Invalid("Choose daily, weekly or monthly", field="frequency")
    return moment.astimezone(UTC)


def _on_day(moment: datetime, day: int) -> datetime:
    """Day 31 falls on the last day of shorter months."""
    return moment.replace(day=min(day, calendar.monthrange(moment.year, moment.month)[1]))
