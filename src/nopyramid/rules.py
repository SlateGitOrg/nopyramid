"""Overtime rule sets. Every worked minute gets exactly one of REG, OT or DT.

``flsa``: straight-time minutes beyond 40 hours in the workweek are OT.

``ca``: within a workday, minutes 0-480 are straight time, 480-720 are OT and beyond 720 are DT.
When all seven workdays of the workweek have worked minutes, the seventh day is paid OT for its
first 8 hours and DT beyond. Straight-time minutes beyond 40 hours in the workweek are OT, assigned
chronologically; OT and DT minutes already earned by the daily or seventh-day rules never count
toward the 40, which is what stops the same hour being paid twice (no pyramiding).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from nopyramid.calendar import DaySegment, week_days

REG, OT, DT = "REG", "OT", "DT"
BUCKETS = (REG, OT, DT)
DAILY_OT_AFTER = 8 * 60
DAILY_DT_AFTER = 12 * 60
SEVENTH_DAY_DT_AFTER = 8 * 60
WEEKLY_OT_AFTER = 40 * 60


@dataclass(frozen=True)
class Labelled:
    """A run of worked real minutes with one bucket."""

    start: int
    end: int
    bucket: str
    workday: date
    site: str

    @property
    def minutes(self) -> int:
        return self.end - self.start


def seven_day_week(segments: list[DaySegment], week_start: date) -> bool:
    worked = {segment.workday for segment in segments if segment.minutes > 0}
    return all(day in worked for day in week_days(week_start))


def allocate(segments: list[DaySegment], rule_set: str, week_start: date) -> list[Labelled]:
    """Label the minutes of one employee-week under ``rule_set`` ("ca" or "flsa")."""
    if rule_set not in ("ca", "flsa"):
        raise ValueError(f"unknown rule set {rule_set!r}")
    ordered = sorted(segments, key=lambda s: (s.start, s.end))
    california = rule_set == "ca"
    seventh = (
        week_days(week_start)[-1] if california and seven_day_week(ordered, week_start) else None
    )
    day_minutes: dict[date, int] = {}
    straight = 0
    out: list[Labelled] = []

    def emit(segment: DaySegment, cursor: int, length: int, bucket: str) -> None:
        if (
            out
            and out[-1].bucket == bucket
            and out[-1].end == cursor
            and (out[-1].workday == segment.workday and out[-1].site == segment.site)
        ):
            previous = out.pop()
            out.append(
                Labelled(previous.start, cursor + length, bucket, segment.workday, segment.site)
            )
        else:
            out.append(Labelled(cursor, cursor + length, bucket, segment.workday, segment.site))

    for segment in ordered:
        cursor = segment.start
        while cursor < segment.end:
            remaining = segment.end - cursor
            position = day_minutes.get(segment.workday, 0)
            counts_as_straight = False
            if segment.workday == seventh:
                if position < SEVENTH_DAY_DT_AFTER:
                    bucket, chunk = OT, min(remaining, SEVENTH_DAY_DT_AFTER - position)
                else:
                    bucket, chunk = DT, remaining
            elif california and position >= DAILY_DT_AFTER:
                bucket, chunk = DT, remaining
            elif california and position >= DAILY_OT_AFTER:
                bucket, chunk = OT, min(remaining, DAILY_DT_AFTER - position)
            else:
                chunk = remaining
                if california:
                    chunk = min(chunk, DAILY_OT_AFTER - position)
                counts_as_straight = True
                if straight >= WEEKLY_OT_AFTER:
                    bucket = OT
                else:
                    bucket, chunk = REG, min(chunk, WEEKLY_OT_AFTER - straight)
            emit(segment, cursor, chunk, bucket)
            day_minutes[segment.workday] = position + chunk
            if counts_as_straight:
                straight += chunk
            cursor += chunk
    return out


def bucket_minutes(labelled: list[Labelled]) -> dict[str, int]:
    totals = dict.fromkeys(BUCKETS, 0)
    for run in labelled:
        totals[run.bucket] += run.minutes
    return totals
