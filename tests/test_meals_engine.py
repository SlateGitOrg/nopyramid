"""California meal premiums, held weeks and exceptions flowing through the engine."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

from nopyramid.engine import _week_of_exception, run_payroll
from nopyramid.meals import Shift, build_shifts, evaluate_shift
from nopyramid.punches import PunchException, PunchRow, parse_timestamp
from nopyramid.reports import exception_records
from support import LA, SUNDAY, TX, Punches, make_employer, only_row

MONDAY = SUNDAY + timedelta(days=1)


def test_nine_hour_shift_without_a_meal_earns_one_premium_hour() -> None:
    employer = make_employer()
    punches = Punches(employer)
    punches.shift(MONDAY, "08:00", 540)
    payroll = punches.run()
    row = only_row(payroll)
    assert row.meal_premiums == 1
    assert row.meal_premium_pay == Decimal("20.00")  # one hour at the regular rate
    assert payroll.meal_findings[0].reason == "no_meal"
    assert row.gross == row.pay.straight_pay + row.pay.overtime_premium + Decimal("20.00")


def test_waiver_covers_five_and_a_half_hours_but_not_six_and_a_half() -> None:
    employer = make_employer(waiver=True)
    short = Punches(employer)
    short.shift(MONDAY, "08:00", 330)
    assert only_row(short.run()).meal_premiums == 0
    longer = Punches(employer)
    longer.shift(MONDAY, "08:00", 390)
    assert only_row(longer.run()).meal_premiums == 1
    no_waiver = Punches(make_employer())
    no_waiver.shift(MONDAY, "08:00", 330)
    assert only_row(no_waiver.run()).meal_premiums == 1


def test_five_hour_shift_needs_no_meal() -> None:
    punches = Punches(make_employer())
    punches.shift(MONDAY, "08:00", 300)
    assert only_row(punches.run()).meal_premiums == 0


def test_first_meal_must_start_before_the_end_of_the_fifth_hour() -> None:
    employer = make_employer()
    on_time, late = Punches(employer), Punches(employer)
    on_time.shift(MONDAY, "08:00", 480, (300,))  # starts after exactly 5 hours worked
    late.shift(MONDAY, "08:00", 480, (301,))
    assert only_row(on_time.run()).meal_premiums == 0
    payroll = late.run()
    assert only_row(payroll).meal_premiums == 1
    assert payroll.meal_findings[0].reason == "late_meal"


def test_short_meal_does_not_count() -> None:
    punches = Punches(make_employer())
    punches.shift(MONDAY, "08:00", 480, (240,), meal_len=29)
    assert only_row(punches.run()).meal_premiums == 1


def test_eleven_hour_shift_needs_a_second_meal() -> None:
    employer = make_employer()
    one, two = Punches(employer), Punches(employer)
    one.shift(MONDAY, "06:00", 660, (240,))
    two.shift(MONDAY, "06:00", 660, (240, 570))
    payroll = one.run()
    assert payroll.meal_findings[0].reason == "no_second_meal"
    assert only_row(two.run()).meal_premiums == 0


def test_at_most_one_premium_per_workday() -> None:
    employer = make_employer()
    punches = Punches(employer)
    punches.shift(MONDAY, "04:00", 400)  # no meal
    punches.shift(MONDAY, "14:00", 400)  # no meal, a separate shift the same workday
    assert only_row(punches.run()).meal_premiums == 1


def test_gap_under_an_hour_is_one_shift_and_acts_as_the_meal() -> None:
    employer = make_employer()
    punches = Punches(employer)
    punches.span("E1", LA, "work", 1000, 1000 + 240)
    punches.span("E1", LA, "work", 1000 + 240 + 45, 1000 + 240 + 45 + 240)
    assert punches.run().meal_findings == []
    shifts = build_shifts([(0, 240), (285, 525), (600, 700)])
    assert [s.worked for s in shifts] == [480, 100]


def test_meal_rules_do_not_apply_under_flsa() -> None:
    punches = Punches(make_employer())
    punches.shift(MONDAY, "08:00", 540, site=TX)
    assert only_row(punches.run()).meal_premiums == 0


def test_evaluate_shift_direct() -> None:
    assert evaluate_shift(Shift(0, 100, ((0, 100),))) is None
    assert evaluate_shift(Shift(0, 400, ((0, 400),))) == "no_meal"


def row(line, emp, site, kind, start, end) -> PunchRow:
    return PunchRow(line, emp, site, kind, parse_timestamp(start), parse_timestamp(end))


def test_exception_holds_the_employee_week_and_is_never_paid_silently() -> None:
    employer = make_employer(employees=("E1", "E2"))
    punches = Punches(employer)
    for emp in ("E1", "E2"):
        punches.shift(MONDAY, "08:00", 480, (240,), emp=emp)
        punches.shift(MONDAY + timedelta(days=1), "08:00", 480, (240,), emp=emp)
    punches.rows.append(
        row(99, "E2", LA, "work", "2026-10-21T08:00-07:00", "2026-10-21T09:00-07:00")
    )
    punches.rows.append(
        row(100, "E2", LA, "work", "2026-10-21T08:30-07:00", "2026-10-21T09:30-07:00")
    )
    payroll = punches.run()
    assert [r.employee_id for r in payroll.register] == ["E1"]
    assert [(h.employee_id, h.week_start) for h in payroll.held] == [("E2", SUNDAY)]
    assert "overlap" in payroll.held[0].reason
    records = exception_records(payroll)
    assert {r["type"] for r in records} == {"punch", "held_week"}
    assert [r["code"] for r in records if r["type"] == "punch"] == ["overlap", "overlap"]


def test_unknown_site_and_employee_are_exceptions_not_pay() -> None:
    employer = make_employer()
    rows = [
        row(2, "E1", "nowhere", "work", "2026-10-19T08:00-07:00", "2026-10-19T16:00-07:00"),
        row(3, "E9", LA, "work", "2026-10-19T08:00-07:00", "2026-10-19T16:00-07:00"),
    ]
    payroll = run_payroll(rows, [], employer)
    assert payroll.register == []
    assert [e.code for e in payroll.exceptions] == ["unknown_site", "unknown_employee"]
    assert len(payroll.held) == 2


def test_week_across_rule_sets_is_held_not_guessed() -> None:
    employer = make_employer()
    punches = Punches(employer)
    punches.shift(MONDAY, "08:00", 480, (240,), site=LA)
    punches.shift(MONDAY + timedelta(days=1), "08:00", 480, (240,), site=TX)
    payroll = punches.run()
    assert payroll.register == []
    assert payroll.held[0].reason.startswith("mixed_rule_sets")


def test_week_boundary_splits_an_overnight_shift_between_workweeks() -> None:
    employer = make_employer()
    punches = Punches(employer)
    punches.shift(date(2026, 10, 24), "22:00", 480, (240,))  # Saturday night into Sunday
    payroll = punches.run()
    assert sorted(r.week_start for r in payroll.register) == [
        date(2026, 10, 18),
        date(2026, 10, 25),
    ]
    assert sum(r.pay.worked_minutes for r in payroll.register) == 480


def test_a_meal_row_of_an_hour_or_more_splits_the_shift() -> None:
    # 4 h, a 70-minute meal, then 6 h: two shifts by the 60-minute rule, so the second shift has
    # no meal inside it and earns a premium although a timely meal was taken.
    shifts = build_shifts([(0, 240), (310, 670)])
    assert [s.worked for s in shifts] == [240, 360]
    assert evaluate_shift(shifts[0]) is None
    assert evaluate_shift(shifts[1]) == "no_meal"
    # The same hours with a 59-minute break are one shift with a timely meal.
    joined = build_shifts([(0, 240), (299, 659)])
    assert len(joined) == 1 and evaluate_shift(joined[0]) is None


def test_exception_at_an_unknown_site_lands_in_the_workday_week() -> None:
    employer = replace(make_employer(), workday_start_hour=6)
    # 02:00 on Sunday belongs to the Saturday workday when workdays start at 06:00.
    early = PunchException("E1", "nowhere", 2, "missing_out_punch", "x",
                           parse_timestamp("2026-10-18T02:00-07:00"))  # fmt: skip
    assert _week_of_exception(early, employer) == SUNDAY - timedelta(days=7)
    later = replace(early, at=parse_timestamp("2026-10-18T06:00-07:00"))
    assert _week_of_exception(later, employer) == SUNDAY
