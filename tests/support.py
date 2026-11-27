"""Builders shared by the tests: employers, punch rows and a one-call payroll run."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal

from nopyramid.calendar import Employee, Employer, NightDifferential, Site
from nopyramid.engine import Payroll, run_payroll
from nopyramid.punches import PunchRow, from_minutes, to_minutes

LA = "la"
TX = "tx"
SUNDAY = date(2026, 10, 18)  # a Sunday; the week has no daylight-saving change
DST_SUNDAY = date(2026, 11, 1)  # the fall-back Sunday in the US


def make_employer(
    night: str = "0",
    rate: str = "20.00",
    waiver: bool = False,
    employees: tuple[str, ...] = ("E1",),
) -> Employer:
    return Employer(
        workday_start_hour=0,
        workweek_start=6,
        sites={
            LA: Site(LA, "America/Los_Angeles", "ca"),
            TX: Site(TX, "America/Chicago", "flsa"),
        },
        employees={e: Employee(e, Decimal(rate), waiver) for e in employees},
        night=NightDifferential(Decimal(night), time(22, 0), time(6, 0)),
    )


class Punches:
    """Collects PunchRows with running line numbers."""

    def __init__(self, employer: Employer) -> None:
        self.employer = employer
        self.rows: list[PunchRow] = []

    def span(self, emp: str, site: str, kind: str, start: int, end: int, raw=None) -> None:
        tz = self.employer.sites[site].tz
        stamp = lambda m: from_minutes(m).astimezone(tz)  # noqa: E731
        raw_start, raw_end = (stamp(raw[0]), stamp(raw[1])) if raw else (None, None)
        self.rows.append(
            PunchRow(
                len(self.rows) + 2, emp, site, kind, stamp(start), stamp(end), raw_start, raw_end
            )
        )

    def shift(
        self,
        day: date,
        start: str,
        worked: int,
        meals: tuple[int, ...] = (),
        emp: str = "E1",
        site: str = LA,
        meal_len: int = 30,
    ) -> int:
        """A shift starting at local HH:MM on ``day``; ``meals`` are offsets from the start.

        Returns the real start minute. The work span covers the meals.
        """
        hour, _, minute = start.partition(":")
        tz = self.employer.sites[site].tz
        first = to_minutes(datetime.combine(day, time(int(hour), int(minute)), tzinfo=tz))
        self.span(emp, site, "work", first, first + worked + meal_len * len(meals))
        for offset in meals:
            self.span(emp, site, "meal", first + offset, first + offset + meal_len)
        return first

    def run(self, rule_override: str | None = None) -> Payroll:
        return run_payroll(self.rows, [], self.employer, rule_override)


def week_of(employer: Employer, hours: list[float | int], first: date = SUNDAY, **kw) -> Punches:
    """One 08:00 shift per listed day (0 skips the day), with a compliant meal per shift."""
    punches = Punches(employer)
    for offset, h in enumerate(hours):
        if h:
            minutes = int(h * 60)
            meals = (240,) if minutes <= 600 else (240, 570)
            punches.shift(first + timedelta(days=offset), "06:00", minutes, meals, **kw)
    return punches


def only_row(payroll: Payroll, emp: str = "E1"):
    rows = [r for r in payroll.register if r.employee_id == emp]
    assert len(rows) == 1, rows
    return rows[0]
