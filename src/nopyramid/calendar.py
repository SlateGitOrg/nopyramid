"""Employer configuration and workday / workweek arithmetic in site local time.

Everything the engine measures is a real UTC minute. A site's time zone only decides where the
workday and workweek boundaries fall and which minutes are night minutes, so a fall-back night
keeps its extra hour.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

from nopyramid.punches import from_minutes, to_minutes

RULE_SETS = ("ca", "flsa")
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


@dataclass(frozen=True)
class Site:
    name: str
    timezone: str
    rules: str

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


@dataclass(frozen=True)
class Employee:
    employee_id: str
    base_rate: Decimal
    meal_waiver: bool = False


@dataclass(frozen=True)
class NightDifferential:
    amount: Decimal = Decimal("0")
    start: time = time(22, 0)
    end: time = time(6, 0)


@dataclass(frozen=True)
class Employer:
    workday_start_hour: int = 0
    workweek_start: int = 6  # index into WEEKDAYS; 6 is Sunday
    sites: dict[str, Site] = field(default_factory=dict)
    employees: dict[str, Employee] = field(default_factory=dict)
    night: NightDifferential = field(default_factory=NightDifferential)


def _parse_clock(text: str) -> time:
    hour, _, minute = str(text).partition(":")
    return time(int(hour), int(minute or 0))


def _mapping(value: Any, what: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{what} must be a mapping")
    return value


def _decimal(value: Any, what: str) -> Decimal:
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"{what} {value!r} is not a number") from None
    if not number.is_finite():
        raise ValueError(f"{what} {value!r} is not a finite number")
    return number


def employer_from_dict(data: dict[str, Any]) -> Employer:
    """Build and validate an Employer from parsed YAML; every problem is a ValueError."""
    data = _mapping(data, "the employer file")
    try:
        start_hour = int(data.get("workday_start_hour", 0))
    except (TypeError, ValueError):
        raise ValueError("workday_start_hour must be a whole number") from None
    if not 0 <= start_hour <= 23:
        raise ValueError("workday_start_hour must be between 0 and 23")
    week_name = str(data.get("workweek_start", "sunday")).lower()
    if week_name not in WEEKDAYS:
        raise ValueError(f"workweek_start {week_name!r} is not a weekday name")
    sites: dict[str, Site] = {}
    for name, entry in _mapping(data.get("sites"), "sites").items():
        entry = _mapping(entry, f"site {name}")
        rules = str(entry.get("rules", "")).lower()
        if rules not in RULE_SETS:
            raise ValueError(f"site {name}: rules must be one of {', '.join(RULE_SETS)}")
        zone = str(entry.get("timezone", ""))
        try:
            ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"site {name}: unknown time zone {zone!r}") from None
        sites[str(name)] = Site(str(name), zone, rules)
    employees: dict[str, Employee] = {}
    for emp_id, entry in _mapping(data.get("employees"), "employees").items():
        entry = _mapping(entry, f"employee {emp_id}")
        if "base_rate" not in entry:
            raise ValueError(f"employee {emp_id}: base_rate is required")
        rate = _decimal(entry["base_rate"], f"employee {emp_id}: base_rate")
        if rate <= 0:
            raise ValueError(f"employee {emp_id}: base_rate must be positive")
        employees[str(emp_id)] = Employee(str(emp_id), rate, bool(entry.get("meal_waiver", False)))
    raw_night = _mapping(data.get("night_differential"), "night_differential")
    night = NightDifferential(
        _decimal(raw_night.get("amount", "0"), "night_differential amount"),
        _parse_clock(raw_night.get("start", "22:00")),
        _parse_clock(raw_night.get("end", "06:00")),
    )
    return Employer(start_hour, WEEKDAYS.index(week_name), sites, employees, night)


def employer_to_dict(employer: Employer) -> dict[str, Any]:
    return {
        "workday_start_hour": employer.workday_start_hour,
        "workweek_start": WEEKDAYS[employer.workweek_start],
        "night_differential": {
            "amount": str(employer.night.amount),
            "start": employer.night.start.strftime("%H:%M"),
            "end": employer.night.end.strftime("%H:%M"),
        },
        "sites": {
            s.name: {"timezone": s.timezone, "rules": s.rules}
            for s in sorted(employer.sites.values(), key=lambda s: s.name)
        },
        "employees": {
            e.employee_id: {"base_rate": str(e.base_rate), "meal_waiver": e.meal_waiver}
            for e in sorted(employer.employees.values(), key=lambda e: e.employee_id)
        },
    }


def load_employer(path: Path) -> Employer:
    with Path(path).open(encoding="utf-8") as handle:
        try:
            data = yaml.safe_load(handle)
        except yaml.YAMLError as error:
            raise ValueError(f"{path} is not valid YAML: {error}") from None
    return employer_from_dict(data or {})


def dump_employer(employer: Employer) -> str:
    return yaml.safe_dump(employer_to_dict(employer), sort_keys=False)


def workday_of(minute: int, tz: ZoneInfo, start_hour: int) -> date:
    """The workday (a calendar date) a real UTC minute belongs to in site local time."""
    local = from_minutes(minute).astimezone(tz).replace(tzinfo=None)
    return (local - timedelta(hours=start_hour)).date()


def workday_start_minute(day: date, tz: ZoneInfo, start_hour: int) -> int:
    return to_minutes(datetime.combine(day, time(start_hour), tzinfo=tz))


def week_start_of(day: date, employer: Employer) -> date:
    return day - timedelta(days=(day.weekday() - employer.workweek_start) % 7)


def week_days(week_start: date) -> list[date]:
    return [week_start + timedelta(days=offset) for offset in range(7)]


@dataclass(frozen=True)
class DaySegment:
    """Worked real minutes [start, end) inside one workday of one site."""

    start: int
    end: int
    site: str
    workday: date
    week: date

    @property
    def minutes(self) -> int:
        return self.end - self.start


def split_workdays(start: int, end: int, site: Site, employer: Employer) -> list[DaySegment]:
    """Cut [start, end) at every workday boundary in the site's local time."""
    tz, hour = site.tz, employer.workday_start_hour
    pieces: list[DaySegment] = []
    cursor = start
    while cursor < end:
        day = workday_of(cursor, tz, hour)
        boundary = workday_start_minute(day + timedelta(days=1), tz, hour)
        if boundary <= cursor:
            boundary = cursor + 1
        stop = min(end, boundary)
        pieces.append(DaySegment(cursor, stop, site.name, day, week_start_of(day, employer)))
        cursor = stop
    return pieces


def night_minutes(start: int, end: int, tz: ZoneInfo, night: NightDifferential) -> int:
    """Minutes of [start, end) that fall inside the local night window, in real time."""
    if night.amount == 0 or end <= start:
        return 0
    first = from_minutes(start).astimezone(tz).date() - timedelta(days=1)
    last = from_minutes(end).astimezone(tz).date()
    wraps = night.end <= night.start
    total = 0
    day = first
    while day <= last:
        window_start = to_minutes(datetime.combine(day, night.start, tzinfo=tz))
        close_day = day + timedelta(days=1) if wraps else day
        window_end = to_minutes(datetime.combine(close_day, night.end, tzinfo=tz))
        total += max(0, min(end, window_end) - max(start, window_start))
        day += timedelta(days=1)
    return total
