"""Per-day allocation table for one employee-week."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from nopyramid.calendar import week_days
from nopyramid.engine import Payroll, RegisterRow
from nopyramid.rules import DT, OT, REG


@dataclass(frozen=True)
class DayLine:
    workday: date
    worked: int
    reg: int
    ot: int
    dt: int


def explain_week(payroll: Payroll, employee_id: str, week_start: date) -> list[DayLine] | None:
    """Per-workday minutes by bucket, or None when the employee-week is not in the register."""
    runs = payroll.allocations.get((employee_id, week_start))
    if runs is None:
        return None
    lines = []
    for day in week_days(week_start):
        minutes = {REG: 0, OT: 0, DT: 0}
        for run in runs:
            if run.workday == day:
                minutes[run.bucket] += run.minutes
        lines.append(DayLine(day, sum(minutes.values()), minutes[REG], minutes[OT], minutes[DT]))
    return lines


def register_row(payroll: Payroll, employee_id: str, week_start: date) -> RegisterRow | None:
    for row in payroll.register:
        if row.employee_id == employee_id and row.week_start == week_start:
            return row
    return None
