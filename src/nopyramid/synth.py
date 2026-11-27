"""Seeded synthetic time-clock export (60 employees, 3 sites, 2026-10-18 to 2026-11-14).

Realistic properties: base rates $18-$32, day, swing and overnight shifts of about 8 hours with a
30-minute meal, five workdays a week, a night differential of +$2.00/h for 22:00-06:00. The
fall-back night of 2026-11-01 sits inside the range. Planted patterns, listed in ``PLANTED``:

- four employees work all seven workdays of one workweek,
- five workdays exceed 12 hours,
- three shifts miss or delay a required meal,
- two overnight shifts run across the daylight-saving change,
- one California site whose clock rounds in-punches up and out-punches down to the quarter hour,
  and one that rounds to the nearest quarter on punches spread evenly around the quarter marks,
- two bad punch rows (a missing out-punch and an overlap).
"""

from __future__ import annotations

import csv
import random
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path

from nopyramid.calendar import Employee, Employer, NightDifferential, Site, dump_employer
from nopyramid.punches import (
    COLUMNS,
    PunchException,
    PunchRow,
    from_minutes,
    read_punches,
    to_minutes,
)

SEED = 23
FIRST_WEEK = date(2026, 10, 18)
WEEKS = 4

BIASED_SITE = "la-dock"
NEUTRAL_SITE = "sd-hub"
FLSA_SITE = "dallas-yard"

PLANTED = {
    "seven_day": {"E005": date(2026, 10, 25), "E017": date(2026, 11, 1),
                  "E031": date(2026, 11, 8), "E040": date(2026, 10, 18)},
    "over_12h": {"E002": date(2026, 10, 21), "E006": date(2026, 10, 29), "E019": date(2026, 11, 4),
                 "E024": date(2026, 11, 10), "E036": date(2026, 10, 22)},
    "meal_misses": {"E009": ("no_meal", date(2026, 10, 27)),
                    "E026": ("late_meal", date(2026, 11, 3)),
                    "E037": ("no_second_meal", date(2026, 11, 10))},
    "dst_overnight": {"E011": BIASED_SITE, "E028": NEUTRAL_SITE},
    "bad_punches": {"E044": "missing_out_punch", "E048": "overlap"},
}  # fmt: skip
OVERNIGHT = {"E011", "E014", "E028", "E030"}
SWING = set(range(7, 60, 4))
NEUTRAL_OFFSETS = tuple(range(-7, 8))
DST_NIGHT = date(2026, 10, 31)
OVER_12 = set(PLANTED["over_12h"].items())
MEALS_MISSED = {(e, v[1]): v[0] for e, v in PLANTED["meal_misses"].items()}


@dataclass(frozen=True)
class SynthData:
    employer: Employer
    punches_csv: str

    def rows(self) -> tuple[list[PunchRow], list[PunchException]]:
        return read_punches(StringIO(self.punches_csv))


def build_employer(rng: random.Random) -> Employer:
    sites = {
        BIASED_SITE: Site(BIASED_SITE, "America/Los_Angeles", "ca"),
        NEUTRAL_SITE: Site(NEUTRAL_SITE, "America/Los_Angeles", "ca"),
        FLSA_SITE: Site(FLSA_SITE, "America/Chicago", "flsa"),
    }
    employees = {}
    for number in range(1, 61):
        rate = Decimal(rng.randrange(1800, 3201, 25)) / 100
        employees[f"E{number:03d}"] = Employee(
            f"E{number:03d}", rate.quantize(Decimal("0.01")), meal_waiver=number % 10 == 0
        )
    return Employer(
        workday_start_hour=0,
        workweek_start=6,
        sites=sites,
        employees=employees,
        night=NightDifferential(Decimal("2.00"), time(22, 0), time(6, 0)),
    )


def site_of(employee_number: int) -> str:
    if employee_number <= 22:
        return BIASED_SITE
    return NEUTRAL_SITE if employee_number <= 42 else FLSA_SITE


class _Writer:
    def __init__(self, employer: Employer, rng: random.Random) -> None:
        self.employer = employer
        self.rng = rng
        self.records: list[dict[str, str]] = []
        self.cycle = 0

    def stamp(self, minute: int, site: str) -> str:
        local = from_minutes(minute).astimezone(self.employer.sites[site].tz)
        return local.isoformat(timespec="minutes")

    def emit(self, emp: str, site: str, kind: str, start: int, end: int | None, raw=None) -> None:
        record = dict.fromkeys(COLUMNS, "")
        record.update(employee_id=emp, site=site, kind=kind, start=self.stamp(start, site))
        if end is not None:
            record["end"] = self.stamp(end, site)
        if raw:
            record["raw_start"] = self.stamp(raw[0], site)
            record["raw_end"] = self.stamp(raw[1], site)
        self.records.append(record)

    def clock_pair(
        self, site: str, start: int, end: int
    ) -> tuple[int, int, tuple[int, int] | None]:
        """Rounded (start, end) as the clock records them and the raw punches behind them."""
        if site == BIASED_SITE:
            return start, end, (start - self.rng.randint(1, 14), end + self.rng.randint(1, 14))
        if site == NEUTRAL_SITE:
            offsets = []
            for _ in range(2):
                offsets.append(NEUTRAL_OFFSETS[self.cycle % len(NEUTRAL_OFFSETS)])
                self.cycle += 1
            return start, end, (start + offsets[0], end + offsets[1])
        return start + self.rng.randint(0, 9), end + self.rng.randint(0, 9), None

    def shift(self, emp: str, site: str, start: int, worked: int, meals: list[int]) -> None:
        """One shift. ``meals`` are span offsets (minutes after start) of 30-minute meals."""
        span = worked + 30 * len(meals)
        begin, finish, raw = self.clock_pair(site, start, start + span)
        self.emit(emp, site, "work", begin, finish, raw)
        for offset in meals:
            length = 30 if site != FLSA_SITE else 30 + self.rng.choice([0, 0, 0, 2, 5])
            self.emit(emp, site, "meal", start + offset, start + offset + length)


def local_minute(day: date, clock: time, site: Site) -> int:
    return to_minutes(datetime.combine(day, clock, tzinfo=site.tz))


def generate(seed: int = SEED) -> SynthData:
    rng = random.Random(seed)
    employer = build_employer(rng)
    writer = _Writer(employer, rng)
    last_day = FIRST_WEEK + timedelta(days=7 * WEEKS - 1)
    seven = PLANTED["seven_day"]

    for number in range(1, 61):
        emp = f"E{number:03d}"
        site_name = site_of(number)
        site = employer.sites[site_name]
        for week in range(WEEKS):
            week_start = FIRST_WEEK + timedelta(days=7 * week)
            days = [week_start + timedelta(days=n) for n in range(7)]
            if seven.get(emp) == week_start:
                chosen = days
            else:
                chosen = sorted(rng.sample(days, 5))
            forced = {d for (e, d) in OVER_12 | set(MEALS_MISSED) if e == emp and d in days}
            if emp in ("E011", "E028") and week == 1:
                forced.add(DST_NIGHT)
            chosen = sorted(set(chosen) | forced)
            if emp in ("E014", "E030", "E050"):
                chosen = [d for d in chosen if d != DST_NIGHT]
            for day in chosen:
                if day > last_day or (day == last_day and emp in OVERNIGHT):
                    continue
                _one_day(writer, emp, site, number, day, rng)
    _planted_bad_rows(writer, employer, rng)
    out = StringIO()
    csv_writer = csv.DictWriter(out, COLUMNS, lineterminator="\n")
    csv_writer.writeheader()
    csv_writer.writerows(writer.records)
    return SynthData(employer, out.getvalue())


def _one_day(writer, emp, site, number, day, rng) -> None:
    if emp in OVERNIGHT:
        clock = time(22, 0)
    elif number in SWING:
        clock = time(13, 0) if number % 2 else time(13, 30)
    else:
        clock = rng.choice([time(6, 0), time(7, 0), time(7, 30), time(8, 0)])
    if (emp, day) in OVER_12 or (emp, day) in MEALS_MISSED:
        clock = time(6, 0)  # planted long and meal-missing days stay inside one workday
    start = local_minute(day, clock, site)
    worked = rng.choice([450, 480, 480, 510, 540, 570])
    meals = [240]
    if emp in OVERNIGHT and day == DST_NIGHT and emp in PLANTED["dst_overnight"]:
        # 22:00 PDT to 07:00 PST is 600 real minutes; 01:30 PST is 270 minutes after the start.
        worked, meals = 570, [270]
    elif (emp, day) in OVER_12:
        worked, meals = 780, [240, 570]
    elif (emp, day) in MEALS_MISSED:
        kind = MEALS_MISSED[(emp, day)]
        worked, meals = {"no_meal": (540, []), "late_meal": (480, [360]),
                         "no_second_meal": (660, [240])}[kind]  # fmt: skip
    writer.shift(emp, site.name, start, worked, meals)


def _planted_bad_rows(writer: _Writer, employer: Employer, rng: random.Random) -> None:
    site = employer.sites[FLSA_SITE]
    start = local_minute(date(2026, 11, 10), time(8, 0), site)
    writer.emit("E044", FLSA_SITE, "work", start + 7, None)  # missing out-punch
    first = local_minute(date(2026, 10, 29), time(21, 0), site)
    writer.emit("E048", FLSA_SITE, "work", first, first + 240)
    writer.emit("E048", FLSA_SITE, "work", first + 120, first + 360)  # overlaps the row above


def write_dataset(directory: Path, seed: int = SEED) -> tuple[Path, Path]:
    data = generate(seed)
    directory.mkdir(parents=True, exist_ok=True)
    punches = directory / "punches.csv"
    employer = directory / "employer.yaml"
    punches.write_text(data.punches_csv, encoding="utf-8")
    employer.write_text(dump_employer(data.employer), encoding="utf-8")
    return punches, employer
