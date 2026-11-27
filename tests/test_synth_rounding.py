"""The seeded export: planted patterns are recovered and the rounding audit finds the bias."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from functools import cache

from nopyramid.calendar import Site, split_workdays
from nopyramid.engine import rows_from_raw, run_payroll, worked_pieces
from nopyramid.punches import parse_timestamp, to_intervals, to_minutes
from nopyramid.rounding import audit_rounding, punch_gains, sign_test_p
from nopyramid.rules import REG
from nopyramid.synth import (
    BIASED_SITE,
    FIRST_WEEK,
    NEUTRAL_SITE,
    PLANTED,
    SEED,
    generate,
)
from support import SUNDAY, Punches, make_employer


@cache
def dataset():
    data = generate(SEED)
    rows, exceptions = data.rows()
    return data, rows, exceptions, run_payroll(rows, exceptions, data.employer)


def test_generator_is_deterministic_and_seed_sensitive() -> None:
    assert generate(23).punches_csv == generate(23).punches_csv
    assert generate(24).punches_csv != generate(23).punches_csv


def test_dataset_shape() -> None:
    data, rows, _, payroll = dataset()
    assert len(data.employer.employees) == 60
    assert {s.timezone for s in data.employer.sites.values()} == {
        "America/Los_Angeles",
        "America/Chicago",
    }
    assert {r.site for r in rows} == set(data.employer.sites)
    last = max(r.end for r in rows).date()
    assert FIRST_WEEK <= min(r.start for r in rows).date() and last <= date(2026, 11, 15)
    assert len(payroll.register) + len(payroll.held) == 240
    rates = {e.base_rate for e in data.employer.employees.values()}
    assert min(rates) >= 18 and max(rates) <= 32


def test_bad_punches_are_listed_and_their_weeks_held_out() -> None:
    _, _, loader_exceptions, payroll = dataset()
    codes = sorted((e.employee_id, e.code) for e in payroll.exceptions)
    assert codes == [
        ("E044", "missing_out_punch"),
        ("E048", "overlap"),
        ("E048", "overlap"),
    ]
    assert [e.code for e in loader_exceptions] == ["missing_out_punch"]
    held = {(h.employee_id, h.week_start) for h in payroll.held}
    assert held == {("E044", date(2026, 11, 8)), ("E048", date(2026, 10, 25))}
    assert not {(r.employee_id, r.week_start) for r in payroll.register} & held


def test_seven_day_weeks_get_the_seventh_day_rule() -> None:
    _, _, _, payroll = dataset()
    for emp, week in PLANTED["seven_day"].items():
        runs = payroll.allocations[(emp, week)]
        seventh = week + timedelta(days=6)
        assert {r.workday for r in runs} == {week + timedelta(days=n) for n in range(7)}
        assert all(r.bucket != REG for r in runs if r.workday == seventh)


def test_long_days_reach_double_time() -> None:
    _, _, _, payroll = dataset()
    for emp, day in PLANTED["over_12h"].items():
        week = day - timedelta(days=(day.weekday() + 1) % 7)
        dt = sum(
            r.minutes
            for r in payroll.allocations[(emp, week)]
            if r.workday == day and r.bucket == "DT"
        )
        assert dt == 60  # a 13-hour day: one hour beyond 12


def test_meal_misses_are_recovered_with_the_right_reason() -> None:
    _, _, _, payroll = dataset()
    found = {(f.employee_id, f.workday): f.reason for f in payroll.meal_findings}
    expected = {(e, v[1]): v[0] for e, v in PLANTED["meal_misses"].items()}
    assert found == expected
    assert payroll.total_gross() > 0
    assert sum(r.meal_premiums for r in payroll.register) == 3


def test_dst_overnight_shifts_are_measured_in_real_minutes() -> None:
    data, rows, _, _ = dataset()
    shift_start = parse_timestamp("2026-10-31T22:00-07:00")
    assert set(PLANTED["dst_overnight"]) == {"E011", "E028"}
    for emp, site_name in PLANTED["dst_overnight"].items():
        work = next(
            r for r in rows if r.employee_id == emp and r.kind == "work" and r.start == shift_start
        )
        meals = [
            r
            for r in rows
            if r.employee_id == emp and r.kind == "meal" and work.start <= r.start < work.end
        ]
        pieces = worked_pieces(to_intervals([work, *meals]))
        assert sum(end - start for _, start, end in pieces) == 570  # not 510
        site = data.employer.sites[site_name]
        days = [
            (p.workday, p.minutes)
            for _, s, e in pieces
            for p in split_workdays(s, e, site, data.employer)
        ]
        assert sum(m for d, m in days if d == date(2026, 10, 31)) == 120
        assert sum(m for d, m in days if d == date(2026, 11, 1)) == 450


def test_biased_clock_is_found_and_priced_from_raw_punches() -> None:
    data, rows, exceptions, payroll = dataset()
    audits = {a.site: a for a in audit_rounding(rows, data.employer, exceptions)}
    biased = audits[BIASED_SITE]
    assert biased.verdict == "biased" and biased.p_value < 0.001
    assert biased.favour == 0 and biased.against_share == 1.0 and biased.net_minutes < 0
    raw = run_payroll(rows_from_raw(rows), exceptions, data.employer)
    by_site = lambda p, s: sum((r.gross for r in p.register if r.site == s), Decimal("0.00"))  # noqa: E731
    assert biased.dollars_owed == by_site(raw, BIASED_SITE) - by_site(payroll, BIASED_SITE)
    assert biased.dollars_owed > 1000


def test_neutral_clock_is_not_flagged() -> None:
    data, rows, exceptions, _ = dataset()
    neutral = {a.site: a for a in audit_rounding(rows, data.employer, exceptions)}[NEUTRAL_SITE]
    assert neutral.verdict == "neutral" and neutral.p_value >= 0.05
    assert abs(neutral.net_minutes) < 10
    assert abs(neutral.dollars_owed) < 100


def test_site_without_raw_punches_is_not_audited() -> None:
    data, rows, exceptions, _ = dataset()
    assert {a.site for a in audit_rounding(rows, data.employer, exceptions)} == {
        BIASED_SITE,
        NEUTRAL_SITE,
    }


def test_sign_test_exact_values() -> None:
    assert sign_test_p(0, 0) == 1.0
    assert sign_test_p(10, 5) == 1.0
    assert sign_test_p(10, 10) == 2 / 1024
    assert sign_test_p(10, 0) == 2 / 1024
    assert abs(sign_test_p(10, 8) - 112 / 1024) < 1e-12  # 2 x (45 + 10 + 1) / 1024


def test_punch_gain_signs() -> None:
    _, rows, _, _ = dataset()
    work = next(r for r in rows if r.site == BIASED_SITE and r.kind == "work")
    assert all(g < 0 for g in punch_gains(work))
    plain = next(r for r in rows if r.raw_start is None)
    assert punch_gains(plain) == []


def _rounded_week(employer, site_for_day, start_pad: int, end_pad: int):
    """Four 8 h shifts whose clock punches sit ``start_pad``/``end_pad`` minutes off the raw ones.

    A positive ``start_pad`` means the clock start is earlier than the raw start (the employee
    gains); a positive ``end_pad`` means the clock end is later (the employee gains).
    """
    punches = Punches(employer)
    for n in range(4):
        site = site_for_day(n)
        tz = employer.sites[site].tz
        first = to_minutes(datetime.combine(SUNDAY + timedelta(days=n), time(8), tzinfo=tz))
        punches.span(
            "E1", site, "work", first - start_pad, first + 480 + end_pad,
            raw=(first, first + 480),
        )  # fmt: skip
    return punches


def test_a_clock_that_favours_staff_is_biased_in_the_other_direction() -> None:
    punches = _rounded_week(make_employer(), lambda n: "la", 10, 10)
    employer = punches.employer
    (audit,) = audit_rounding(punches.rows, employer)
    assert audit.verdict == "biased" and audit.p_value < 0.05
    assert audit.direction == "favour" and audit.net_minutes > 0
    assert audit.dollars_owed < 0  # paying from raw punches would pay staff less

    against = _rounded_week(make_employer(), lambda n: "la", -10, -10)
    (audit,) = audit_rounding(against.rows, against.employer)
    assert audit.verdict == "biased" and audit.direction == "against"
    assert audit.dollars_owed > 0


def test_neutral_audit_direction_is_even() -> None:
    _, rows, exceptions, _ = dataset()
    audits = {a.site: a for a in audit_rounding(rows, dataset()[0].employer, exceptions)}
    assert audits[NEUTRAL_SITE].direction == "even"
    assert audits[BIASED_SITE].direction == "against"


def test_weeks_at_two_sites_carry_a_site_list_and_stay_out_of_per_site_dollars() -> None:
    employer = make_employer()
    employer.sites["la+x"] = Site("la+x", "America/Los_Angeles", "ca")  # a "+" in a site name
    single = _rounded_week(employer, lambda n: "la+x", -10, -10)
    (alone,) = audit_rounding(single.rows, employer)
    assert alone.site == "la+x" and alone.dollars_owed > 0  # not mistaken for a multi-site week

    employer.sites["la2"] = Site("la2", "America/Los_Angeles", "ca")
    mixed = _rounded_week(employer, lambda n: "la" if n % 2 else "la2", -10, -10)
    payroll = run_payroll(mixed.rows, [], employer)
    (row,) = payroll.register
    assert row.sites == ("la", "la2") and row.site == "la+la2"
    audits = {a.site: a for a in audit_rounding(mixed.rows, employer)}
    assert audits["la"].dollars_owed == 0 and audits["la2"].dollars_owed == 0
