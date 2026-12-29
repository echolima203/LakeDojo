"""When a job runs next."""

import calendar
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AfterValidator, BaseModel, Field, StringConstraints


def _known_zone(name: str) -> str:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as error:
        raise ValueError("not a time zone") from error
    return name


Zone = Annotated[str, StringConstraints(max_length=64), AfterValidator(_known_zone)]


class Often(BaseModel):
    every: Literal["minutes"]
    minutes: Literal[5, 10, 15, 30]


class Hourly(BaseModel):
    every: Literal["hour"]
    minute: Annotated[int, Field(ge=0, le=59)]


class Daily(BaseModel):
    every: Literal["day"]
    time: time


class Weekly(BaseModel):
    every: Literal["week"]
    time: time
    days: Annotated[set[Annotated[int, Field(ge=0, le=6)]], Field(min_length=1)]
    """0 is Monday."""


class Monthly(BaseModel):
    every: Literal["month"]
    time: time
    day: Annotated[int, Field(ge=1, le=31)]
    """In a shorter month, its last day."""


Schedule = Annotated[Often | Hourly | Daily | Weekly | Monthly, Field(discriminator="every")]


def next_run(schedule: Schedule, zone: str, after: datetime) -> datetime:
    """The first moment later than `after`, by the clock of that time zone."""
    here = ZoneInfo(zone)
    if isinstance(schedule, Often):
        start = after.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        return start + timedelta(minutes=(after.minute // schedule.minutes + 1) * schedule.minutes)
    if isinstance(schedule, Hourly):
        moment = after.astimezone(UTC).replace(second=0, microsecond=0) + timedelta(minutes=1)
        while moment.astimezone(here).minute != schedule.minute:
            moment += timedelta(minutes=1)
        return moment
    day = after.astimezone(here).date()
    while True:
        # A time that is skipped when the clocks go forward becomes an hour later.
        moment = datetime.combine(day, schedule.time.replace(second=0, microsecond=0, tzinfo=None), here)
        if moment.astimezone(UTC) > after and _fits(schedule, day):
            return moment.astimezone(UTC)
        day += timedelta(days=1)


def _fits(schedule: Schedule, day: date) -> bool:
    if isinstance(schedule, Weekly):
        return day.weekday() in schedule.days
    if isinstance(schedule, Monthly):
        return day.day == min(schedule.day, calendar.monthrange(day.year, day.month)[1])
    return True
