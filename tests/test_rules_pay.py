"""Hand-worked weeks that pin each overtime rule and the regular-rate arithmetic."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from nopyramid.calendar import DaySegment
from nopyramid.rate import cents
from nopyramid.rules import allocate, bucket_minutes
from support import DST_SUNDAY, LA, SUNDAY, Punches, make_employer, only_row, week_of


def hours(minutes: int) -> Decimal:
    return Decimal(minutes) / 60


def test_ca_weekdays_ten_hours_pay_daily_overtime() -> None:
    employer = make_employer()
    row = only_row(week_of(employer, [0, 10, 10, 10, 10, 10, 0]).run())
    pay = row.pay
    assert (hours(pay.reg_minutes), hours(pay.ot_minutes), hours(pay.dt_minutes)) == (40, 10, 0)
    assert row.gross == Decimal("1100.00")


def test_flsa_gives_same_gross_for_ten_hour_weekdays() -> None:
    employer = make_employer()
    row = only_row(week_of(employer, [0, 10, 10, 10, 10, 10, 0]).run("flsa"))
    assert row.gross == Decimal("1100.00")
    assert hours(row.pay.ot_minutes) == 10


def test_ca_seventh_day_is_paid_overtime_not_pyramided() -> None:
    employer = make_employer()
    row = only_row(week_of(employer, [8] * 7).run())
    pay = row.pay
    # Sunday-Thursday fill the 40 straight-time hours, Friday's 8 are weekly OT, Saturday's 8 are
    # seventh-day OT, and no hour is counted in both.
    assert (hours(pay.reg_minutes), hours(pay.ot_minutes), hours(pay.dt_minutes)) == (40, 16, 0)
    assert row.gross == Decimal("1280.00")


def test_ca_six_days_are_not_a_seventh_day_week() -> None:
    employer = make_employer()
    pay = only_row(week_of(employer, [8, 8, 8, 8, 8, 8, 0]).run()).pay
    assert (hours(pay.reg_minutes), hours(pay.ot_minutes), hours(pay.dt_minutes)) == (40, 8, 0)


def test_ca_seventh_day_beyond_eight_hours_is_double_time() -> None:
    employer = make_employer()
    pay = only_row(week_of(employer, [8, 8, 8, 8, 8, 8, 9.5]).run()).pay
    assert hours(pay.dt_minutes) == Decimal("1.5")
    assert hours(pay.ot_minutes) == 8 + 8


def test_ca_daily_double_time_and_flsa_comparison() -> None:
    employer = make_employer()
    punches = week_of(employer, [0, 14, 8, 8, 8, 8, 0])
    ca = only_row(punches.run())
    assert (hours(ca.pay.reg_minutes), hours(ca.pay.ot_minutes), hours(ca.pay.dt_minutes)) == (
        40, 4, 2,
    )  # fmt: skip
    assert ca.gross == Decimal("1000.00")
    flsa = only_row(punches.run("flsa"))
    assert hours(flsa.pay.ot_minutes) == 6
    assert flsa.gross == Decimal("980.00")


def test_weekly_overtime_counts_only_straight_time_hours() -> None:
    # Mon 12 h (8 REG + 4 daily OT), Tue-Fri 8 h: only 40 straight-time hours, so no weekly OT.
    employer = make_employer()
    pay = only_row(week_of(employer, [0, 12, 8, 8, 8, 8, 0]).run()).pay
    assert (hours(pay.reg_minutes), hours(pay.ot_minutes)) == (40, 4)


def test_regular_rate_includes_night_differential() -> None:
    employer = make_employer(night="2.00")
    punches = Punches(employer)
    for offset in range(1, 6):  # Monday to Friday
        day = SUNDAY + timedelta(days=offset)
        punches.shift(day, "14:30", 9 * 60, (210,))  # 18:00 meal, runs to 24:00
    row = only_row(punches.run())
    assert hours(row.pay.reg_minutes) == 40 and hours(row.pay.ot_minutes) == 5
    assert row.pay.straight_pay == Decimal("920.00")
    assert row.pay.regular_rate.quantize(Decimal("0.0001")) == Decimal("20.4444")
    assert row.pay.overtime_premium == Decimal("51.11")
    assert row.gross == Decimal("971.11")
    assert row.pay.night_minutes == 5 * 120


def test_overtime_priced_on_base_rate_would_be_lower() -> None:
    # Same week, but the differential removed: the regular-rate effect is the $0.45 gap in premium.
    plain = only_row(week_of(make_employer(), [0, 9, 9, 9, 9, 9, 0]).run())
    assert plain.pay.overtime_premium == Decimal("50.00")


def test_fall_back_overnight_shift_counts_real_minutes() -> None:
    employer = make_employer(night="2.00")
    punches = Punches(employer)
    start = punches.shift(date(2026, 10, 31), "22:00", 570, (270,))
    assert start > 0
    payroll = punches.run()
    saturday_week, sunday_week = sorted(payroll.register, key=lambda r: r.week_start)
    pay = [saturday_week.pay, sunday_week.pay]
    assert sum(p.worked_minutes for p in pay) == 570  # not 510: the wall clock repeats 01:00-02:00
    assert sum(p.night_minutes for p in pay) == 510
    assert sum(p.worked_minutes - p.night_minutes for p in pay) == 60
    per_day: dict[date, int] = {}
    for run in [r for runs in payroll.allocations.values() for r in runs]:
        per_day[run.workday] = per_day.get(run.workday, 0) + run.minutes
    assert per_day == {date(2026, 10, 31): 120, DST_SUNDAY: 450}
    assert all(p.ot_minutes == 0 and p.dt_minutes == 0 for p in pay)


def test_cents_round_half_up_on_line_totals() -> None:
    assert cents(Decimal("9.025")) == Decimal("9.03")
    assert cents(Decimal("9.015")) == Decimal("9.02")
    employer = make_employer(rate="18.05")
    punches = Punches(employer)
    punches.shift(SUNDAY, "08:00", 30)  # 0.5 h x 18.05 = 9.025
    assert only_row(punches.run()).pay.straight_pay == Decimal("9.03")


def test_allocation_runs_are_merged_and_chronological() -> None:
    employer = make_employer()
    payroll = week_of(employer, [0, 10, 0, 0, 0, 0, 0]).run()
    runs = payroll.allocations[("E1", SUNDAY)]
    assert [(r.bucket, r.minutes) for r in runs] == [("REG", 240), ("REG", 240), ("OT", 120)]
    assert all(a.end <= b.start for a, b in zip(runs, runs[1:], strict=False))


def test_unknown_rule_set_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown rule set"):
        allocate([], "texas", SUNDAY)


# Property tests ---------------------------------------------------------------------------------


@st.composite
def random_week(draw):
    first = draw(st.sampled_from([SUNDAY, DST_SUNDAY]))
    days = []
    for offset in range(7):
        worked = draw(st.integers(0, 900))
        if worked:
            latest = 1440 - worked
            days.append((offset, draw(st.integers(0, latest)), worked))
    return first, days


def punches_for(first, days, base="20.00", night="2.00") -> Punches:
    employer = make_employer(night=night, rate=base)
    punches = Punches(employer)
    tz = employer.sites[LA].tz
    from datetime import datetime, time

    from nopyramid.punches import to_minutes

    for offset, start, worked in days:
        midnight = to_minutes(datetime.combine(first + timedelta(days=offset), time(0), tzinfo=tz))
        punches.span("E1", LA, "work", midnight + start, midnight + start + worked)
    return punches


@settings(max_examples=200, deadline=None)
@given(random_week(), st.sampled_from(["ca", "flsa"]))
def test_every_worked_minute_lands_in_exactly_one_bucket(week, rule_set) -> None:
    first, days = week
    punches = punches_for(*week)
    payroll = punches.run(rule_set)
    total_worked = sum(worked for _, _, worked in days)
    labelled = [run for runs in payroll.allocations.values() for run in runs]
    assert sum(bucket_minutes(labelled).values()) == total_worked
    covered = sorted((run.start, run.end) for run in labelled)
    assert all(
        a_end <= b_start for (_, a_end), (b_start, _) in zip(covered, covered[1:], strict=False)
    )
    if total_worked:
        pay = only_row(payroll).pay
        assert pay.reg_minutes + pay.ot_minutes + pay.dt_minutes == total_worked


@st.composite
def spaced_week(draw):
    """Shifts of at most 5 hours, each at least 200 minutes from every other shift."""
    first = draw(st.sampled_from([SUNDAY, DST_SUNDAY]))
    base = draw(st.integers(15, 40))
    days = []
    for offset in range(7):
        cursor = 100
        for _ in range(draw(st.integers(0, 3))):
            worked = draw(st.integers(1, 299))
            gap = draw(st.integers(90, 200))
            start = cursor + (gap if cursor > 100 else 0)
            if start + worked + 1 > 1300:
                break
            days.append((offset, start, worked))
            cursor = start + worked
    return first, days, str(base)


@settings(max_examples=200, deadline=None)
@given(spaced_week(), st.data(), st.sampled_from(["ca", "flsa"]))
def test_one_more_worked_minute_never_lowers_gross(week, data, rule_set) -> None:
    # Scope: shifts of at most 5 h at least 90 min apart (so no meal premium and no shift merging)
    # with a base rate of at least $15 against a $2 night differential. See the next test and the
    # README for the cases outside it.
    first, days, base = week
    if not days:
        return
    before = punches_for(first, days, base).run(rule_set)
    pick = data.draw(st.integers(0, len(days) - 1))
    longer = [(o, s, w + 1) if i == pick else (o, s, w) for i, (o, s, w) in enumerate(days)]
    after = punches_for(first, longer, base).run(rule_set)
    assert after.total_gross() >= before.total_gross()


def test_one_more_worked_minute_can_lower_gross_when_it_merges_shifts_and_drops_a_meal_premium():
    # The property above is deliberately restricted. Here the 101st minute of the first shift
    # closes a 60-minute gap to 59, the two shifts merge, the 30-minute-plus gap now counts as a
    # compliant meal, and the $20.00 premium for the second shift's missing meal disappears.
    def week(first_worked: int) -> Punches:
        punches = Punches(make_employer())
        punches.shift(SUNDAY, "06:00", first_worked)
        punches.shift(SUNDAY, "08:40", 301)
        return punches

    before = only_row(week(100).run("ca"))
    after = only_row(week(101).run("ca"))
    assert (before.meal_premiums, after.meal_premiums) == (1, 0)
    assert after.pay.worked_minutes == before.pay.worked_minutes + 1
    assert after.gross < before.gross


@settings(max_examples=200, deadline=None)
@given(random_week())
def test_california_gross_is_never_below_flsa_gross(week) -> None:
    punches = punches_for(*week)
    assert punches.run("ca").total_gross() >= punches.run("flsa").total_gross()


def test_segments_sorted_regardless_of_input_order() -> None:
    day = date(2026, 10, 19)
    a = DaySegment(100, 200, LA, day, SUNDAY)
    b = DaySegment(300, 400, LA, day, SUNDAY)
    assert allocate([b, a], "flsa", SUNDAY) == allocate([a, b], "flsa", SUNDAY)
