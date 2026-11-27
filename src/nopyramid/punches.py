"""Punch export loader, validator and conversion to real UTC minute intervals.

A punch row is one span: ``kind`` is ``work`` (paid) or ``meal`` (unpaid break inside a work
span). ``start``/``end`` are what the clock recorded and what pay is computed from;
``raw_start``/``raw_end`` optionally hold the unrounded punches for the rounding audit.
Every timestamp is ISO 8601 local time with a UTC offset and a whole minute.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TextIO

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
ONE_MINUTE = timedelta(minutes=1)
MAX_SPAN_MINUTES = 24 * 60
KINDS = ("work", "meal")
COLUMNS = ("employee_id", "site", "kind", "start", "end", "raw_start", "raw_end")
REQUIRED_COLUMNS = ("employee_id", "site", "kind", "start", "end")


def to_minutes(moment: datetime) -> int:
    """Whole minutes since the Unix epoch, in real (UTC) time."""
    return (moment.astimezone(UTC) - EPOCH) // ONE_MINUTE


def from_minutes(minutes: int) -> datetime:
    return EPOCH + minutes * ONE_MINUTE


class PunchError(ValueError):
    """A timestamp that cannot be used, with a machine-readable code."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


def parse_timestamp(text: str) -> datetime:
    text = text.strip()
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        raise PunchError("bad_timestamp", f"cannot parse {text!r}") from None
    if moment.utcoffset() is None:
        raise PunchError("no_utc_offset", f"{text!r} has no UTC offset")
    if moment.second or moment.microsecond:
        raise PunchError("not_whole_minute", f"{text!r} is not a whole minute")
    return moment


@dataclass(frozen=True)
class PunchRow:
    line: int
    employee_id: str
    site: str
    kind: str
    start: datetime
    end: datetime
    raw_start: datetime | None = None
    raw_end: datetime | None = None


@dataclass(frozen=True)
class PunchException:
    employee_id: str
    site: str
    line: int
    code: str
    detail: str
    at: datetime | None = None


@dataclass(frozen=True)
class Interval:
    """A validated span in real UTC minutes."""

    line: int
    employee_id: str
    site: str
    kind: str
    start: int
    end: int

    @property
    def minutes(self) -> int:
        return self.end - self.start


def _optional(text: str | None) -> str:
    return (text or "").strip()


def _parse_record(line: int, record: dict[str, str | None]) -> PunchRow | PunchException:
    employee = _optional(record.get("employee_id"))
    site = _optional(record.get("site"))
    kind = _optional(record.get("kind")).lower()
    texts = {name: _optional(record.get(name)) for name in ("start", "end", "raw_start", "raw_end")}
    parsed: dict[str, datetime | None] = {}
    first_error: PunchException | None = None

    def fail(code: str, detail: str) -> None:
        nonlocal first_error
        if first_error is None:
            first_error = PunchException(employee, site, line, code, detail)

    if not employee or not site:
        fail("missing_field", "employee_id and site are required")
    if kind not in KINDS:
        fail("bad_kind", f"kind {kind!r} is not work or meal")
    for name, text in texts.items():
        parsed[name] = None
        if not text:
            continue
        try:
            parsed[name] = parse_timestamp(text)
        except PunchError as error:
            fail(error.code, f"{name}: {error.detail}")
    at = parsed["start"] or parsed["end"]
    if parsed["start"] is None and not texts["start"]:
        fail("missing_in_punch", "row has no start punch")
    if parsed["end"] is None and not texts["end"]:
        fail("missing_out_punch", "row has no end punch")
    if bool(texts["raw_start"]) != bool(texts["raw_end"]):
        fail("partial_raw", "raw_start and raw_end must both be present or both blank")
    if first_error is not None:
        return PunchException(
            first_error.employee_id, first_error.site, line, first_error.code,
            first_error.detail, at,
        )  # fmt: skip
    start, end = parsed["start"], parsed["end"]
    assert start is not None and end is not None
    return PunchRow(line, employee, site, kind, start, end, parsed["raw_start"], parsed["raw_end"])


def read_punches(handle: TextIO) -> tuple[list[PunchRow], list[PunchException]]:
    """Parse a punch CSV. Unusable rows become exceptions, never silent drops."""
    reader = csv.DictReader(handle)
    missing = [name for name in REQUIRED_COLUMNS if name not in (reader.fieldnames or [])]
    if missing:
        raise ValueError(f"punch file is missing columns: {', '.join(missing)}")
    rows: list[PunchRow] = []
    exceptions: list[PunchException] = []
    for line, record in enumerate(reader, start=2):
        result = _parse_record(line, record)
        if isinstance(result, PunchRow):
            rows.append(result)
        else:
            exceptions.append(result)
    return rows, exceptions


def load_punches(path: Path) -> tuple[list[PunchRow], list[PunchException]]:
    with Path(path).open(newline="", encoding="utf-8") as handle:
        return read_punches(handle)


def _span_problem(start: datetime, end: datetime) -> tuple[str, str] | None:
    minutes = to_minutes(end) - to_minutes(start)
    if minutes <= 0:
        return "non_positive_span", f"span is {minutes} minutes"
    if minutes > MAX_SPAN_MINUTES:
        return "span_over_24h", f"span is {minutes} minutes"
    return None


def validate_rows(rows: Iterable[PunchRow]) -> tuple[list[PunchRow], list[PunchException]]:
    """Split rows into usable ones and exceptions.

    Checks: span length (positive, at most 24 h) for the clock and raw punches, overlaps between
    spans of the same kind, and meals that sit outside every work span.
    """
    pool = list(rows)
    bad: dict[int, PunchException] = {}

    def flag(index: int, code: str, detail: str) -> None:
        row = pool[index]
        bad.setdefault(
            index, PunchException(row.employee_id, row.site, row.line, code, detail, row.start)
        )

    for index, row in enumerate(pool):
        problem = _span_problem(row.start, row.end)
        if problem is None and row.raw_start is not None and row.raw_end is not None:
            problem = _span_problem(row.raw_start, row.raw_end)
        if problem:
            flag(index, *problem)

    groups: dict[tuple[str, str], list[int]] = {}
    for index, row in enumerate(pool):
        if index not in bad:
            groups.setdefault((row.employee_id, row.kind), []).append(index)
    for indexes in groups.values():
        indexes.sort(key=lambda i: (to_minutes(pool[i].start), pool[i].line))
        reach, holder = None, None
        for index in indexes:
            start, end = to_minutes(pool[index].start), to_minutes(pool[index].end)
            if reach is not None and start < reach and holder is not None:
                other = pool[holder]
                flag(index, "overlap", f"overlaps the span on line {other.line}")
                flag(holder, "overlap", f"overlaps the span on line {pool[index].line}")
            if reach is None or end > reach:
                reach, holder = end, index

    work_by_employee: dict[str, list[tuple[int, int]]] = {}
    for index, row in enumerate(pool):
        if row.kind == "work" and index not in bad:
            work_by_employee.setdefault(row.employee_id, []).append(
                (to_minutes(row.start), to_minutes(row.end))
            )
    for index, row in enumerate(pool):
        if row.kind != "meal" or index in bad:
            continue
        spans = work_by_employee.get(row.employee_id, [])
        start, end = to_minutes(row.start), to_minutes(row.end)
        if not any(w_start <= start and end <= w_end for w_start, w_end in spans):
            flag(index, "meal_outside_work", "meal is not inside a work span")

    valid = [row for index, row in enumerate(pool) if index not in bad]
    exceptions = sorted(bad.values(), key=lambda e: (e.employee_id, e.line, e.code))
    return valid, exceptions


def to_intervals(rows: Iterable[PunchRow]) -> list[Interval]:
    return [
        Interval(r.line, r.employee_id, r.site, r.kind, to_minutes(r.start), to_minutes(r.end))
        for r in rows
    ]
