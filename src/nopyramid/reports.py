"""Output writers: payroll register CSV, exceptions CSV and the Markdown summary."""

from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path

from nopyramid.calendar import Employer
from nopyramid.engine import Payroll, RegisterRow
from nopyramid.rate import RATE_PLACES
from nopyramid.rounding import SiteAudit

REGISTER_COLUMNS = (
    "employee_id", "site", "rule_set", "workweek_start", "reg_hours", "ot_hours", "dt_hours",
    "regular_rate", "straight_pay", "overtime_premium", "meal_premiums", "meal_premium_pay",
    "gross",
)  # fmt: skip
EXCEPTION_COLUMNS = ("type", "employee_id", "site", "week_start", "line", "code", "detail")


def hours(minutes: int) -> str:
    """Minutes as hours to two places (minutes / 60 never ends in a tie, so the mode is moot)."""
    return str((Decimal(minutes) / 60).quantize(Decimal("0.01")))


def rate_text(value: Decimal) -> str:
    """The regular rate to four places, in the context's default (half-even) rounding."""
    return str(value.quantize(RATE_PLACES))


def format_p(p_value: float) -> str:
    return "<0.0001" if p_value < 0.0001 else f"{p_value:.4f}"


def register_record(row: RegisterRow) -> dict[str, str]:
    pay = row.pay
    return {
        "employee_id": row.employee_id,
        "site": row.site,
        "rule_set": row.rule_set,
        "workweek_start": row.week_start.isoformat(),
        "reg_hours": hours(pay.reg_minutes),
        "ot_hours": hours(pay.ot_minutes),
        "dt_hours": hours(pay.dt_minutes),
        "regular_rate": rate_text(pay.regular_rate),
        "straight_pay": str(pay.straight_pay),
        "overtime_premium": str(pay.overtime_premium),
        "meal_premiums": str(row.meal_premiums),
        "meal_premium_pay": str(row.meal_premium_pay),
        "gross": str(row.gross),
    }


def write_register(payroll: Payroll, path: Path) -> None:
    with Path(path).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, REGISTER_COLUMNS, lineterminator="\n")
        writer.writeheader()
        for row in payroll.register:
            writer.writerow(register_record(row))


def exception_records(payroll: Payroll) -> list[dict[str, str]]:
    records = [
        {
            "type": "punch",
            "employee_id": e.employee_id,
            "site": e.site,
            "week_start": "",
            "line": str(e.line),
            "code": e.code,
            "detail": e.detail,
        }
        for e in payroll.exceptions
    ]
    records += [
        {
            "type": "held_week",
            "employee_id": h.employee_id,
            "site": "",
            "week_start": h.week_start.isoformat(),
            "line": "",
            "code": "held_out",
            "detail": h.reason,
        }
        for h in payroll.held
    ]
    return records


def write_exceptions(payroll: Payroll, path: Path) -> None:
    with Path(path).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, EXCEPTION_COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(exception_records(payroll))


def totals(payroll: Payroll) -> dict[str, int | Decimal]:
    return {
        "employees": len({r.employee_id for r in payroll.register}),
        "employee_weeks": len(payroll.register),
        "reg_minutes": sum(r.pay.reg_minutes for r in payroll.register),
        "ot_minutes": sum(r.pay.ot_minutes for r in payroll.register),
        "dt_minutes": sum(r.pay.dt_minutes for r in payroll.register),
        "meal_premiums": sum(r.meal_premiums for r in payroll.register),
        "gross": payroll.total_gross(),
    }


def markdown_summary(
    payroll: Payroll, audits: list[SiteAudit], employer: Employer | None = None
) -> str:
    t = totals(payroll)
    lines = [
        "# Payroll summary",
        "",
        f"- Employees paid: {t['employees']} ({t['employee_weeks']} employee-weeks)",
        f"- REG hours: {hours(int(t['reg_minutes']))}",
        f"- OT hours: {hours(int(t['ot_minutes']))}",
        f"- DT hours: {hours(int(t['dt_minutes']))}",
        f"- Meal premiums: {t['meal_premiums']}",
        f"- Gross: ${t['gross']:,}",
        f"- Punch exceptions: {len(payroll.exceptions)}",
        f"- Employee-weeks held out of the register: {len(payroll.held)}",
        "",
        "## Exceptions",
        "",
    ]
    if payroll.exceptions:
        lines += ["| employee | line | code | detail |", "|---|---|---|---|"]
        lines += [
            f"| {e.employee_id} | {e.line} | {e.code} | {e.detail} |" for e in payroll.exceptions
        ]
    else:
        lines.append("None.")
    lines += ["", "## Held employee-weeks", ""]
    if payroll.held:
        lines += ["| employee | week | reason |", "|---|---|---|"]
        lines += [f"| {h.employee_id} | {h.week_start} | {h.reason} |" for h in payroll.held]
    else:
        lines.append("None.")
    lines += ["", "## Meal premiums", ""]
    if payroll.meal_findings:
        lines += ["| employee | workday | reason |", "|---|---|---|"]
        lines += [f"| {f.employee_id} | {f.workday} | {f.reason} |" for f in payroll.meal_findings]
    else:
        lines.append("None.")
    if audits:
        lines += ["", "## Rounding audit", "", "| site | net min | against | p | verdict | owed |"]
        lines.append("|---|---|---|---|---|---|")
        lines += [
            f"| {a.site} | {a.net_minutes} | {a.against_share:.1%} | {format_p(a.p_value)} "
            f"| {a.verdict} | ${a.dollars_owed} |"
            for a in audits
        ]
    return "\n".join(lines) + "\n"
