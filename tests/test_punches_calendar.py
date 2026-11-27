"""Punch loading and validation, workday splitting and night-window arithmetic."""

from __future__ import annotations

from datetime import date, time
from decimal import Decimal
from io import StringIO

import pytest

from nopyramid.calendar import (
    Employer,
    NightDifferential,
    dump_employer,
    employer_from_dict,
    load_employer,
    night_minutes,
    split_workdays,
    week_start_of,
    workday_of,
)
from nopyramid.punches import (
    from_minutes,
    parse_timestamp,
    read_punches,
    to_intervals,
    to_minutes,
    validate_rows,
)
from support import LA, make_employer

HEADER = "employee_id,site,kind,start,end,raw_start,raw_end\n"


def load(text: str):
    return read_punches(StringIO(HEADER + text))


def test_loader_parses_rows_and_real_utc_minutes() -> None:
    rows, exceptions = load(
        "E1,la,work,2026-10-31T22:00-07:00,2026-11-01T07:00-08:00,,\n"
        "E1,la,meal,2026-11-01T01:30-08:00,2026-11-01T02:00-08:00,,\n"
    )
    assert exceptions == []
    work, meal = to_intervals(rows)
    assert work.minutes == 600  # nine wall-clock hours plus the repeated hour
    assert meal.minutes == 30


def test_timestamp_without_offset_or_with_seconds_is_an_exception() -> None:
    rows, exceptions = load(
        "E1,la,work,2026-10-19T08:00,2026-10-19T16:00,,\n"
        "E2,la,work,2026-10-19T08:00:30-07:00,2026-10-19T16:00-07:00,,\n"
    )
    assert rows == []
    assert [e.code for e in exceptions] == ["no_utc_offset", "not_whole_minute"]


def test_missing_out_punch_is_reported_with_its_line() -> None:
    rows, exceptions = load("E1,la,work,2026-10-19T08:00-07:00,,,\n")
    assert rows == []
    assert (exceptions[0].code, exceptions[0].line) == ("missing_out_punch", 2)


def test_negative_long_and_overlapping_spans_are_exceptions() -> None:
    rows, _ = load(
        "E1,la,work,2026-10-19T16:00-07:00,2026-10-19T08:00-07:00,,\n"
        "E2,la,work,2026-10-19T08:00-07:00,2026-10-20T09:00-07:00,,\n"
        "E3,la,work,2026-10-19T08:00-07:00,2026-10-19T12:00-07:00,,\n"
        "E3,la,work,2026-10-19T11:00-07:00,2026-10-19T15:00-07:00,,\n"
        "E4,la,work,2026-10-19T08:00-07:00,2026-10-19T12:00-07:00,,\n"
        "E4,la,meal,2026-10-19T13:00-07:00,2026-10-19T13:30-07:00,,\n"
    )
    valid, exceptions = validate_rows(rows)
    codes = {(e.employee_id, e.code) for e in exceptions}
    assert codes == {
        ("E1", "non_positive_span"),
        ("E2", "span_over_24h"),
        ("E3", "overlap"),
        ("E4", "meal_outside_work"),
    }
    assert [r.employee_id for r in valid] == ["E4"]
    assert sum(1 for e in exceptions if e.employee_id == "E3") == 2


def test_missing_columns_and_bad_kind() -> None:
    with pytest.raises(ValueError, match="missing columns: end"):
        read_punches(StringIO("employee_id,site,kind,start\n"))
    _, exceptions = load("E1,la,lunch,2026-10-19T08:00-07:00,2026-10-19T09:00-07:00,,\n")
    assert exceptions[0].code == "bad_kind"


def test_partial_raw_pair_is_rejected() -> None:
    _, exceptions = load(
        "E1,la,work,2026-10-19T08:00-07:00,2026-10-19T16:00-07:00,2026-10-19T07:50-07:00,\n"
    )
    assert exceptions[0].code == "partial_raw"


def test_minute_round_trip() -> None:
    moment = parse_timestamp("2026-11-01T01:30-08:00")
    assert from_minutes(to_minutes(moment)) == moment.astimezone(from_minutes(0).tzinfo)


def test_workday_split_at_local_midnight_on_fall_back_night() -> None:
    employer = make_employer()
    site = employer.sites[LA]
    start = to_minutes(parse_timestamp("2026-10-31T22:00-07:00"))
    end = to_minutes(parse_timestamp("2026-11-01T07:00-08:00"))
    parts = split_workdays(start, end, site, employer)
    assert [(p.workday, p.minutes) for p in parts] == [
        (date(2026, 10, 31), 120),
        (date(2026, 11, 1), 480),
    ]
    assert {p.week for p in parts} == {date(2026, 10, 25), date(2026, 11, 1)}


def test_fall_back_workday_is_twenty_five_hours() -> None:
    employer = make_employer()
    site = employer.sites[LA]
    day_start = to_minutes(parse_timestamp("2026-11-01T00:00-07:00"))
    parts = split_workdays(day_start, day_start + 26 * 60, site, employer)
    assert [p.minutes for p in parts] == [25 * 60, 60]


def test_workday_start_hour_shifts_the_boundary() -> None:
    employer = make_employer()
    tz = employer.sites[LA].tz
    minute = to_minutes(parse_timestamp("2026-10-19T03:00-07:00"))
    assert workday_of(minute, tz, 0) == date(2026, 10, 19)
    assert workday_of(minute, tz, 6) == date(2026, 10, 18)


def test_week_start_follows_configured_day() -> None:
    sunday_start = make_employer()
    monday_start = Employer(workweek_start=0)
    assert week_start_of(date(2026, 10, 24), sunday_start) == date(2026, 10, 18)
    assert week_start_of(date(2026, 10, 24), monday_start) == date(2026, 10, 19)


def test_night_minutes_use_real_time_across_the_repeated_hour() -> None:
    employer = make_employer(night="2.00")
    tz = employer.sites[LA].tz
    night = employer.night
    start = to_minutes(parse_timestamp("2026-10-31T22:00-07:00"))
    end = to_minutes(parse_timestamp("2026-11-01T07:00-08:00"))
    assert night_minutes(start, end, tz, night) == 540
    assert night_minutes(start, end, tz, NightDifferential()) == 0


def test_employer_yaml_round_trip_and_validation(tmp_path) -> None:
    employer = make_employer(night="2.00", employees=("E1", "E2"))
    path = tmp_path / "employer.yaml"
    path.write_text(dump_employer(employer), encoding="utf-8")
    loaded = load_employer(path)
    assert loaded.employees["E2"].base_rate == Decimal("20.00")
    assert loaded.night.amount == Decimal("2.00") and loaded.night.start == time(22, 0)
    assert loaded.sites["tx"].rules == "flsa"
    for bad, message in (
        ({"sites": {"x": {"timezone": "Mars/Base", "rules": "ca"}}}, "unknown time zone"),
        ({"sites": {"x": {"timezone": "UTC", "rules": "tx"}}}, "rules must be one of"),
        ({"workweek_start": "someday"}, "not a weekday"),
        ({"workday_start_hour": 30}, "between 0 and 23"),
        ({"employees": {"E1": {"base_rate": "0"}}}, "must be positive"),
        ({"employees": {"E1": {}}}, "base_rate is required"),
        ({"employees": {"E1": {"base_rate": "lots"}}}, "is not a number"),
        ({"employees": {"E1": {"base_rate": "NaN"}}}, "not a finite number"),
        ({"employees": {"E1": "20"}}, "employee E1 must be a mapping"),
        ({"employees": ["E1"]}, "employees must be a mapping"),
        ({"sites": {"x": "ca"}}, "site x must be a mapping"),
        ({"night_differential": {"amount": "x"}}, "night_differential amount"),
        ({"workday_start_hour": "soon"}, "must be a whole number"),
        (["not", "a", "mapping"], "must be a mapping"),
    ):
        with pytest.raises(ValueError, match=message):
            employer_from_dict(bad)


def test_unparseable_yaml_is_a_value_error(tmp_path) -> None:
    path = tmp_path / "employer.yaml"
    path.write_text("employees: [unclosed\n", encoding="utf-8")
    with pytest.raises(ValueError, match="is not valid YAML"):
        load_employer(path)
