"""Command line behaviour and output files, asserted on whitespace-collapsed text."""

from __future__ import annotations

import csv
import re
from pathlib import Path

from typer.testing import CliRunner

from nopyramid.cli import app
from nopyramid.engine import run_payroll
from nopyramid.reports import REGISTER_COLUMNS, format_p, hours, markdown_summary
from nopyramid.rounding import audit_rounding
from nopyramid.synth import SEED, generate, write_dataset

runner = CliRunner()
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", ANSI.sub("", text)).strip()


def lines(text: str) -> list[str]:
    return [squash(line) for line in ANSI.sub("", text).splitlines() if line.strip()]


SEVEN_DAY_TABLE = [
    "workday day worked REG OT DT",
    "2026-11-01 Sun 8.00 8.00 0.00 0.00",
    "2026-11-02 Mon 7.50 7.50 0.00 0.00",
    "2026-11-03 Tue 9.50 8.00 1.50 0.00",
    "2026-11-04 Wed 8.00 8.00 0.00 0.00",
    "2026-11-05 Thu 8.00 8.00 0.00 0.00",
    "2026-11-06 Fri 8.00 0.50 7.50 0.00",
    "2026-11-07 Sat 9.00 0.00 8.00 1.00",
    "total 58.00 40.00 17.00 1.00",
]


def test_explain_prints_the_seven_day_table_exactly() -> None:
    result = runner.invoke(app, ["explain", "--employee", "E017", "--week", "2026-11-01"])
    assert result.exit_code == 0, result.output
    out = lines(result.output)
    assert out[0] == "E017 workweek 2026-11-01 (CA rules)"
    body = [line for line in out[1:] if not set(line) <= set("─ ")]
    assert body[: len(SEVEN_DAY_TABLE)] == SEVEN_DAY_TABLE
    assert body[len(SEVEN_DAY_TABLE)].startswith("regular rate $18.0000 straight-time $1044.00")
    assert "overtime premium $171.00" in body[len(SEVEN_DAY_TABLE)]
    assert body[-1] == "meal premiums 0 ($0.00) gross $1215.00"


def test_explain_reports_a_held_week_and_rejects_bad_input() -> None:
    held = runner.invoke(app, ["explain", "--employee", "E048", "--week", "2026-10-25"])
    assert held.exit_code == 1
    assert "held out: 2 punch exception(s): overlap" in squash(held.output)
    bad_date = runner.invoke(app, ["explain", "--employee", "E017", "--week", "soon"])
    assert bad_date.exit_code == 2
    not_sunday = runner.invoke(app, ["explain", "--employee", "E017", "--week", "2026-11-02"])
    assert not_sunday.exit_code == 2


def test_audit_rounding_command_prints_both_verdicts() -> None:
    result = runner.invoke(app, ["audit-rounding"])
    assert result.exit_code == 0, result.output
    text = "\n".join(lines(result.output))
    assert re.search(r"la-dock \d+ -\d+ 100\.0% <0\.0001 biased \$[\d,]+\.\d\d", text)
    assert re.search(r"sd-hub \d+ [+-]\d+ 50\.0% 1\.0000 neutral \$\d+\.\d\d", text)


def test_demo_prints_summary_exceptions_audit_and_explain() -> None:
    result = runner.invoke(app, ["demo"])
    assert result.exit_code == 0, result.output
    text = squash(result.output)
    for expected in (
        "Register summary",
        "employees paid 60",
        "held employee-weeks 2",
        "E044 2418 missing_out_punch",
        "E048 2419 overlap",
        "Rounding audit",
        "E017 workweek 2026-11-01",
    ):
        assert expected in text


def test_run_writes_register_exceptions_and_summary(tmp_path: Path) -> None:
    punches, employer = write_dataset(tmp_path / "in", SEED)
    out = tmp_path / "out"
    result = runner.invoke(
        app, ["run", str(punches), "--employer", str(employer), "--out", str(out)]
    )
    assert result.exit_code == 0, result.output
    with (out / "register.csv").open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        register = list(reader)
        assert tuple(reader.fieldnames or ()) == REGISTER_COLUMNS
    assert len(register) == 238
    e017 = next(
        r for r in register if r["employee_id"] == "E017" and r["workweek_start"] == "2026-11-01"
    )
    assert (e017["reg_hours"], e017["ot_hours"], e017["dt_hours"]) == ("40.00", "17.00", "1.00")
    assert e017["gross"] == "1215.00" and e017["rule_set"] == "ca"
    with (out / "exceptions.csv").open(newline="", encoding="utf-8") as handle:
        exceptions = list(csv.DictReader(handle))
    assert [e["code"] for e in exceptions if e["type"] == "punch"] == [
        "missing_out_punch", "overlap", "overlap",
    ]  # fmt: skip
    assert {e["employee_id"] for e in exceptions if e["type"] == "held_week"} == {"E044", "E048"}
    summary = (out / "summary.md").read_text(encoding="utf-8")
    assert "## Rounding audit" in summary and "la-dock" in summary


def test_run_needs_an_employer_file_for_a_punch_csv(tmp_path: Path) -> None:
    punches, _ = write_dataset(tmp_path, SEED)
    result = runner.invoke(
        app, ["explain", str(punches), "--employee", "E017", "--week", "2026-11-01"]
    )
    assert result.exit_code == 2
    assert "--employer is required" in squash(result.output)


def test_demo_out_directory_receives_inputs_and_outputs(tmp_path: Path) -> None:
    result = runner.invoke(app, ["demo", "--out", str(tmp_path)])
    assert result.exit_code == 0
    assert {p.name for p in tmp_path.iterdir()} == {
        "punches.csv", "employer.yaml", "register.csv", "exceptions.csv", "summary.md",
    }  # fmt: skip


def test_formatters() -> None:
    assert hours(450) == "7.50" and hours(1) == "0.02" and hours(0) == "0.00"
    assert format_p(1e-9) == "<0.0001" and format_p(0.04321) == "0.0432"


def test_markdown_summary_without_audits_or_exceptions() -> None:
    data = generate(SEED)
    rows, exceptions = data.rows()
    payroll = run_payroll(rows, exceptions, data.employer)
    audits = audit_rounding(rows, data.employer, exceptions)
    text = markdown_summary(payroll, audits)
    assert "- Employees paid: 60 (238 employee-weeks)" in text
    assert "| E009 | 2026-10-27 | no_meal |" in text
    clean = run_payroll([], [], data.employer)
    assert markdown_summary(clean, []).count("None.") == 3


def test_malformed_employer_config_is_a_clean_error_not_a_traceback(tmp_path: Path) -> None:
    punches, _ = write_dataset(tmp_path, SEED)
    for name, text in (
        ("missing_rate", "employees:\n  E017: {}\n"),
        ("bad_yaml", "employees: [unclosed\n"),
        ("bad_rate", "employees:\n  E017:\n    base_rate: lots\n"),
        ("bad_site", "sites:\n  x: ca\n"),
    ):
        broken = tmp_path / f"{name}.yaml"
        broken.write_text(text, encoding="utf-8")
        result = runner.invoke(app, ["run", str(punches), "--employer", str(broken)])
        assert result.exit_code == 2, (name, result.output)
        assert "Traceback" not in result.output and result.exception.__class__ is SystemExit
