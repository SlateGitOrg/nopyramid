"""Payroll engine: punches in, register rows, held employee-weeks and meal findings out."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal

from nopyramid.calendar import (
    DaySegment,
    Employer,
    split_workdays,
    week_start_of,
    workday_of,
)
from nopyramid.meals import MealFinding, build_shifts, evaluate_shift
from nopyramid.punches import (
    Interval,
    PunchException,
    PunchRow,
    to_intervals,
    to_minutes,
    validate_rows,
)
from nopyramid.rate import WeekPay, cents, meal_premium_pay, price_week
from nopyramid.rules import Labelled, allocate


@dataclass(frozen=True)
class RegisterRow:
    employee_id: str
    sites: tuple[str, ...]  # every site worked that week, sorted
    rule_set: str
    week_start: date
    pay: WeekPay
    meal_premiums: int
    meal_premium_pay: Decimal

    @property
    def site(self) -> str:
        """Display name for CSV and reports: the sites joined with "+"."""
        return "+".join(self.sites)

    @property
    def gross(self) -> Decimal:
        return self.pay.straight_pay + self.pay.overtime_premium + self.meal_premium_pay


@dataclass(frozen=True)
class HeldWeek:
    employee_id: str
    week_start: date
    reason: str


@dataclass
class Payroll:
    register: list[RegisterRow] = field(default_factory=list)
    held: list[HeldWeek] = field(default_factory=list)
    exceptions: list[PunchException] = field(default_factory=list)
    meal_findings: list[MealFinding] = field(default_factory=list)
    allocations: dict[tuple[str, date], list[Labelled]] = field(default_factory=dict)
    rule_sets: dict[tuple[str, date], str] = field(default_factory=dict)

    def total_gross(self) -> Decimal:
        return sum((row.gross for row in self.register), Decimal("0.00"))


def worked_pieces(intervals: list[Interval]) -> list[tuple[str, int, int]]:
    """Work spans minus the meal spans inside them, as (site, start, end) per employee."""
    meals = sorted((i.start, i.end) for i in intervals if i.kind == "meal")
    pieces: list[tuple[str, int, int]] = []
    for work in sorted((i for i in intervals if i.kind == "work"), key=lambda i: (i.start, i.end)):
        cursor = work.start
        for meal_start, meal_end in meals:
            if meal_end <= cursor or meal_start >= work.end:
                continue
            if meal_start > cursor:
                pieces.append((work.site, cursor, meal_start))
            cursor = max(cursor, meal_end)
        if cursor < work.end:
            pieces.append((work.site, cursor, work.end))
    return pieces


def _week_of_exception(exc: PunchException, employer: Employer) -> date | None:
    if exc.at is None:
        return None
    site = employer.sites.get(exc.site)
    if site is None:
        # No site zone to convert to: use the punch's own wall clock, shifted by the workday start.
        local = exc.at.replace(tzinfo=None) - timedelta(hours=employer.workday_start_hour)
        return week_start_of(local.date(), employer)
    day = workday_of(to_minutes(exc.at), site.tz, employer.workday_start_hour)
    return week_start_of(day, employer)


def run_payroll(
    rows: list[PunchRow],
    load_exceptions: list[PunchException],
    employer: Employer,
    rule_override: str | None = None,
) -> Payroll:
    """Allocate, price and register every clean employee-week.

    ``rule_override`` ("ca" or "flsa") prices every site under one rule set, which is how the
    same punches are compared across rule sets.
    """
    usable, found = validate_rows(rows)
    exceptions = list(load_exceptions) + found
    clean: list[PunchRow] = []
    for row in usable:
        if row.site not in employer.sites:
            exceptions.append(
                PunchException(row.employee_id, row.site, row.line, "unknown_site",
                               f"site {row.site!r} is not in the employer config", row.start)
            )  # fmt: skip
        elif row.employee_id not in employer.employees:
            exceptions.append(
                PunchException(row.employee_id, row.site, row.line, "unknown_employee",
                               "employee has no base rate in the employer config", row.start)
            )  # fmt: skip
        else:
            clean.append(row)
    exceptions.sort(key=lambda e: (e.employee_id, e.line, e.code))

    by_employee: dict[str, list[Interval]] = defaultdict(list)
    for interval in to_intervals(clean):
        by_employee[interval.employee_id].append(interval)

    segments: dict[tuple[str, date], list[DaySegment]] = defaultdict(list)
    pieces_by_employee: dict[str, list[tuple[str, int, int]]] = {}
    for employee_id, intervals in by_employee.items():
        pieces = worked_pieces(intervals)
        pieces_by_employee[employee_id] = pieces
        for site_name, start, end in pieces:
            for part in split_workdays(start, end, employer.sites[site_name], employer):
                segments[(employee_id, part.week)].append(part)

    held_reasons: dict[tuple[str, date], list[str]] = defaultdict(list)
    held_all: dict[str, list[str]] = defaultdict(list)
    for exc in exceptions:
        if not exc.employee_id:
            continue
        week = _week_of_exception(exc, employer)
        if week is None:
            held_all[exc.employee_id].append(exc.code)
        else:
            held_reasons[(exc.employee_id, week)].append(exc.code)
    for employee_id, codes in held_all.items():
        for emp, week in list(segments):
            if emp == employee_id:
                held_reasons[(emp, week)].extend(codes)

    payroll = Payroll(exceptions=exceptions)
    findings = _meal_findings(pieces_by_employee, employer, employee_rules=rule_override)
    premiums: dict[tuple[str, date], int] = defaultdict(int)
    for finding in findings:
        premiums[(finding.employee_id, week_start_of(finding.workday, employer))] += 1

    keys = sorted(set(segments) | set(held_reasons))
    for key in keys:
        employee_id, week = key
        if key in held_reasons:
            payroll.held.append(HeldWeek(employee_id, week, _reason_text(held_reasons[key])))
            continue
        parts = segments[key]
        rule_sets = {rule_override or employer.sites[p.site].rules for p in parts}
        if len(rule_sets) > 1:
            payroll.held.append(
                HeldWeek(employee_id, week, "mixed_rule_sets: sites under different rule sets")
            )
            continue
        rule_set = next(iter(rule_sets))
        labelled = allocate(parts, rule_set, week)
        employee = employer.employees[employee_id]
        pay = price_week(labelled, employee.base_rate, employer.night, _tz_lookup(employer))
        count = premiums.get(key, 0) if rule_set == "ca" else 0
        sites = tuple(sorted({p.site for p in parts}))
        payroll.register.append(
            RegisterRow(employee_id, sites, rule_set, week, pay, count,
                        meal_premium_pay(pay.regular_rate, count))
        )  # fmt: skip
        payroll.allocations[key] = labelled
        payroll.rule_sets[key] = rule_set
    payroll.meal_findings = [
        f
        for f in findings
        if (f.employee_id, week_start_of(f.workday, employer)) in payroll.allocations
    ]
    return payroll


def _reason_text(codes: list[str]) -> str:
    unique = sorted(set(codes))
    return f"{len(codes)} punch exception(s): {', '.join(unique)}"


def _tz_lookup(employer: Employer):
    return lambda name: employer.sites[name].tz


def _meal_findings(
    pieces_by_employee: dict[str, list[tuple[str, int, int]]],
    employer: Employer,
    employee_rules: str | None,
) -> list[MealFinding]:
    """One finding per workday with a non-compliant shift, only where California rules apply."""
    found: dict[tuple[str, date], MealFinding] = {}
    for employee_id, pieces in pieces_by_employee.items():
        site_at_start = {start: site for site, start, _ in pieces}
        waiver = employer.employees[employee_id].meal_waiver
        for shift in build_shifts([(start, end) for _, start, end in pieces]):
            site = employer.sites[site_at_start[shift.start]]
            if (employee_rules or site.rules) != "ca":
                continue
            reason = evaluate_shift(shift, waiver)
            if reason is None:
                continue
            day = workday_of(shift.start, site.tz, employer.workday_start_hour)
            found.setdefault((employee_id, day), MealFinding(employee_id, day, shift.start, reason))
    return [found[key] for key in sorted(found)]


def rows_from_raw(rows: list[PunchRow]) -> list[PunchRow]:
    """The same punches with every rounded punch replaced by its raw punch where one exists."""
    return [
        replace(row, start=row.raw_start, end=row.raw_end)
        if row.raw_start is not None and row.raw_end is not None
        else row
        for row in rows
    ]


__all__ = [
    "HeldWeek",
    "Payroll",
    "RegisterRow",
    "cents",
    "rows_from_raw",
    "run_payroll",
    "worked_pieces",
]
