"""Command line interface: run, explain, audit-rounding and demo."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Annotated

import typer
from rich import box
from rich.console import Console
from rich.table import Table

from nopyramid.calendar import Employer, load_employer
from nopyramid.engine import Payroll, run_payroll
from nopyramid.explain import explain_week, register_row
from nopyramid.punches import PunchException, PunchRow, load_punches
from nopyramid.reports import (
    format_p,
    hours,
    markdown_summary,
    rate_text,
    totals,
    write_exceptions,
    write_register,
)
from nopyramid.rounding import SiteAudit, audit_rounding
from nopyramid.synth import SEED, generate, write_dataset

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Overtime allocation for time-clock exports: one pay bucket per worked minute.",
)

PUNCHES_ARG = Annotated[
    Path | None, typer.Argument(help="Punch CSV. Omit to use the seeded synthetic export.")
]
EMPLOYER_OPT = Annotated[
    Path | None, typer.Option("--employer", help="Employer YAML (required with a punch CSV).")
]


def console() -> Console:
    return Console(width=110, highlight=False, soft_wrap=False)


def _table(title: str, columns: list[tuple[str, str]]) -> Table:
    table = Table(title=title, box=box.SIMPLE_HEAD, title_justify="left", pad_edge=False)
    for name, justify in columns:
        table.add_column(name, justify=justify)  # type: ignore[arg-type]
    return table


def load_inputs(
    punches: Path | None, employer: Path | None
) -> tuple[list[PunchRow], list[PunchException], Employer]:
    if punches is None:
        data = generate(SEED)
        rows, exceptions = data.rows()
        return rows, exceptions, data.employer
    if employer is None:
        raise typer.BadParameter("--employer is required when a punch CSV is given")
    try:
        rows, exceptions = load_punches(punches)
        return rows, exceptions, load_employer(employer)
    except (OSError, ValueError) as error:
        raise typer.BadParameter(str(error)) from None


def summary_table(payroll: Payroll) -> Table:
    t = totals(payroll)
    table = _table("Register summary", [("measure", "left"), ("value", "right")])
    table.add_row("employees paid", str(t["employees"]))
    table.add_row("employee-weeks", str(t["employee_weeks"]))
    table.add_row("REG hours", hours(int(t["reg_minutes"])))
    table.add_row("OT hours", hours(int(t["ot_minutes"])))
    table.add_row("DT hours", hours(int(t["dt_minutes"])))
    table.add_row("meal premiums", str(t["meal_premiums"]))
    table.add_row("gross", f"${t['gross']:,}")
    table.add_row("held employee-weeks", str(len(payroll.held)))
    return table


def exceptions_table(payroll: Payroll) -> Table:
    table = _table(
        "Exceptions",
        [("employee", "left"), ("line", "right"), ("code", "left"), ("detail", "left")],
    )
    for exc in payroll.exceptions:
        table.add_row(exc.employee_id, str(exc.line), exc.code, exc.detail)
    return table


def held_table(payroll: Payroll) -> Table:
    table = _table(
        "Held out of the register", [("employee", "left"), ("week", "left"), ("reason", "left")]
    )
    for held in payroll.held:
        table.add_row(held.employee_id, held.week_start.isoformat(), held.reason)
    return table


def audit_table(audits: list[SiteAudit]) -> Table:
    table = _table(
        "Rounding audit",
        [("site", "left"), ("changed", "right"), ("net min", "right"), ("against", "right"),
         ("p-value", "right"), ("verdict", "left"), ("owed", "right")],
    )  # fmt: skip
    for a in audits:
        table.add_row(
            a.site, str(a.changed), f"{a.net_minutes:+d}", f"{a.against_share:.1%}",
            format_p(a.p_value), a.verdict, f"${a.dollars_owed:,}",
        )  # fmt: skip
    return table


def explain_table(payroll: Payroll, employee_id: str, week: date) -> Table:
    lines = explain_week(payroll, employee_id, week)
    row = register_row(payroll, employee_id, week)
    assert lines is not None and row is not None
    table = _table(
        f"{employee_id} workweek {week} ({row.rule_set.upper()} rules)",
        [("workday", "left"), ("day", "left"), ("worked", "right"), ("REG", "right"),
         ("OT", "right"), ("DT", "right")],
    )  # fmt: skip
    for line in lines:
        table.add_row(
            line.workday.isoformat(), line.workday.strftime("%a"), hours(line.worked),
            hours(line.reg), hours(line.ot), hours(line.dt),
        )  # fmt: skip
    pay = row.pay
    table.add_section()
    table.add_row("total", "", hours(pay.worked_minutes), hours(pay.reg_minutes),
                  hours(pay.ot_minutes), hours(pay.dt_minutes))  # fmt: skip
    return table


def _print_explain(out: Console, payroll: Payroll, employee_id: str, week: date) -> None:
    row = register_row(payroll, employee_id, week)
    if row is None:
        held = [h for h in payroll.held if h.employee_id == employee_id and h.week_start == week]
        reason = f"held out: {held[0].reason}" if held else "no punches in that workweek"
        out.print(f"No register row for {employee_id} in the workweek of {week}: {reason}.")
        raise typer.Exit(1)
    out.print(explain_table(payroll, employee_id, week))
    out.print(
        f"regular rate ${rate_text(row.pay.regular_rate)}  "
        f"straight-time ${row.pay.straight_pay}  overtime premium ${row.pay.overtime_premium}"
    )
    out.print(f"meal premiums {row.meal_premiums} (${row.meal_premium_pay})  gross ${row.gross}")


@app.command()
def run(
    punches: Annotated[Path, typer.Argument(help="Punch CSV export.")],
    employer: Annotated[Path, typer.Option("--employer", help="Employer YAML.")],
    out: Annotated[Path, typer.Option("--out", help="Output directory.")] = Path("out"),
) -> None:
    """Price every clean employee-week and write register.csv, exceptions.csv and summary.md."""
    rows, exceptions, config = load_inputs(punches, employer)
    payroll = run_payroll(rows, exceptions, config)
    audits = audit_rounding(rows, config, exceptions)
    out.mkdir(parents=True, exist_ok=True)
    write_register(payroll, out / "register.csv")
    write_exceptions(payroll, out / "exceptions.csv")
    (out / "summary.md").write_text(markdown_summary(payroll, audits), encoding="utf-8")
    console().print(summary_table(payroll))
    console().print(f"Wrote register.csv, exceptions.csv and summary.md to {out}")


@app.command()
def explain(
    employee: Annotated[str, typer.Option("--employee", help="Employee id.")],
    week: Annotated[str, typer.Option("--week", help="Workweek start date, YYYY-MM-DD.")],
    punches: PUNCHES_ARG = None,
    employer: EMPLOYER_OPT = None,
) -> None:
    """Print the per-day REG/OT/DT allocation for one employee-week."""
    try:
        week_start = date.fromisoformat(week)
    except ValueError:
        raise typer.BadParameter(
            f"{week!r} is not a YYYY-MM-DD date", param_hint="--week"
        ) from None
    rows, exceptions, config = load_inputs(punches, employer)
    if week_start.weekday() != config.workweek_start:
        raise typer.BadParameter(f"{week} is not the first day of a workweek", param_hint="--week")
    _print_explain(console(), run_payroll(rows, exceptions, config), employee, week_start)


@app.command("audit-rounding")
def audit_rounding_command(punches: PUNCHES_ARG = None, employer: EMPLOYER_OPT = None) -> None:
    """Audit punch rounding per site: bias, sign test and the dollars owed."""
    rows, exceptions, config = load_inputs(punches, employer)
    audits = audit_rounding(rows, config, exceptions)
    if not audits:
        console().print("No punches carry raw values, so there is nothing to audit.")
        return
    console().print(audit_table(audits))


@app.command()
def demo(
    out: Annotated[Path | None, typer.Option("--out", help="Also write the files here.")] = None,
) -> None:
    """Run the seeded synthetic export end to end."""
    data = generate(SEED)
    rows, exceptions = data.rows()
    payroll = run_payroll(rows, exceptions, data.employer)
    audits = audit_rounding(rows, data.employer, exceptions)
    screen = console()
    screen.print(summary_table(payroll))
    screen.print(exceptions_table(payroll))
    screen.print(held_table(payroll))
    screen.print(audit_table(audits))
    _print_explain(screen, payroll, "E017", date(2026, 11, 1))
    if out is not None:
        write_dataset(out, SEED)
        write_register(payroll, out / "register.csv")
        write_exceptions(payroll, out / "exceptions.csv")
        (out / "summary.md").write_text(markdown_summary(payroll, audits), encoding="utf-8")
        screen.print(f"Wrote punches.csv, employer.yaml and the outputs to {out}")
