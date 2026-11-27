# nopyramid

[![CI](https://github.com/SlateGitOrg/nopyramid/actions/workflows/ci.yml/badge.svg)](https://github.com/SlateGitOrg/nopyramid/actions/workflows/ci.yml)

![nopyramid](assets/hero.png)

nopyramid is an overtime engine for time-clock punch exports. It measures every worked minute in real UTC time, labels each minute REG, OT or DT exactly once under California or FLSA rules, prices the premiums on the regular rate (so a night differential raises the overtime rate), adds California meal-period premiums, and audits whether a site's punch rounding systematically favours the employer. Bad punches are listed and the affected employee-weeks are held out of the register, never paid silently. The bundled data is synthetic and generated from a fixed seed.

## The problem

A staffing agency runs weekly payroll for about 400 hourly workers in California and Texas from punch exports. Spreadsheet formulas commonly go wrong in the same ways:

- Daily and weekly overtime are both paid on the same hour (pyramiding).
- Overtime is priced on the base rate instead of the regular rate, which includes the night differential.
- A fall-back night shift is counted as 8 hours when 9 were worked, because the wall clock repeats an hour.
- The seventh-consecutive-day rule and meal-period premiums are missed.
- One client site's clock rounds every punch in the employer's favour and nobody notices.

Each of these becomes a wage claim. nopyramid computes them from the punches and explains every number.

## How it works

```mermaid
flowchart LR
    A[Punch CSV<br/>local time + UTC offset] --> B[Validate<br/>exceptions list]
    B --> C[Real UTC<br/>minute intervals]
    C --> D[Split into workdays<br/>and workweeks<br/>site local time]
    D --> E[Allocate per minute<br/>REG / OT / DT<br/>ca or flsa rules]
    E --> F[Regular rate<br/>and premiums]
    C --> M[Meal rules<br/>per shift]
    M --> F
    F --> G[Register CSV<br/>exceptions CSV<br/>Markdown summary]
    B -. held weeks .-> G
    B --> R[Rounding audit<br/>sign test + dollars]
    R --> G
```

Modules, in pipeline order:

- `punches` loads the CSV, validates it (missing out-punch, overlaps, spans that are negative or over 24 hours, meals outside work) and converts to whole UTC minutes.
- `calendar` holds the employer configuration, splits intervals at workday boundaries in each site's time zone, and finds the night-differential minutes.
- `rules` labels minutes. `ca`: minutes 8 to 12 of a workday are OT, beyond 12 are DT, and when all seven workdays of the workweek were worked the seventh day is OT for 8 hours and DT after. Straight-time minutes beyond 40 in the workweek are OT, assigned chronologically. `flsa`: straight-time minutes beyond 40 are OT.
- `rate` computes the regular rate (all straight-time pay including the differential, divided by all hours worked) and gross pay in `Decimal`, rounding half-up only on line totals.
- `meals` evaluates California meal rules per shift (work segments separated by gaps under 60 minutes).
- `rounding` compares clock punches with raw punches per site.
- `engine` ties them together; `reports` writes the outputs; `synth` generates the seeded export; `cli` is the command line.

## Quick start

Python 3.12 or newer.

```bash
python -m venv .venv
.venv/bin/pip install -e ".[dev]"

# Run the seeded synthetic export end to end
.venv/bin/nopyramid demo

# Write the export, config and outputs to a directory, then re-run from those files
.venv/bin/nopyramid demo --out data/
.venv/bin/nopyramid run data/punches.csv --employer data/employer.yaml --out out/

# One employee-week, day by day
.venv/bin/nopyramid explain --employee E017 --week 2026-11-01

# Punch-rounding audit
.venv/bin/nopyramid audit-rounding
```

`run`, `explain` and `audit-rounding` take a punch CSV and `--employer employer.yaml`; without them they use the synthetic export. The punch CSV has columns `employee_id, site, kind, start, end` and optionally `raw_start, raw_end`. `kind` is `work` or `meal`; a meal is an unpaid break inside a work span. Timestamps are ISO 8601 local times with a UTC offset, such as `2026-11-01T01:30-08:00`. The employer YAML lists sites (time zone and `ca` or `flsa` rules), employees (base rate, optional `meal_waiver`), the workweek start day, the workday start hour and the night differential; `data/employer.yaml` written by `demo --out` is a complete example.

## Example output

Output of `nopyramid demo`. The data is synthetic: 60 employees, three sites, workweeks from 2026-10-18 to 2026-11-14.

```text
Register summary

 measure                     value
 ─────────────────────────────────
 employees paid                 60
 employee-weeks                238
 REG hours                 9380.15
 OT hours                   703.25
 DT hours                    10.00
 meal premiums                   3
 gross                 $259,072.34
 held employee-weeks             2

Exceptions

 employee   line   code                detail
 ────────────────────────────────────────────────────────────────────
 E044       2418   missing_out_punch   row has no end punch
 E048       2419   overlap             overlaps the span on line 2420
 E048       2420   overlap             overlaps the span on line 2419

Held out of the register

 employee   week         reason
 ───────────────────────────────────────────────────────────────
 E044       2026-11-08   1 punch exception(s): missing_out_punch
 E048       2026-10-25   2 punch exception(s): overlap

Rounding audit

 site      changed   net min   against   p-value   verdict        owed
 ─────────────────────────────────────────────────────────────────────
 la-dock       884     -6785    100.0%   <0.0001   biased    $3,803.49
 sd-hub        756        +0     50.0%    1.0000   neutral      $24.18

E017 workweek 2026-11-01 (CA rules)

 workday      day   worked     REG      OT     DT
 ────────────────────────────────────────────────
 2026-11-01   Sun     8.00    8.00    0.00   0.00
 2026-11-02   Mon     7.50    7.50    0.00   0.00
 2026-11-03   Tue     9.50    8.00    1.50   0.00
 2026-11-04   Wed     8.00    8.00    0.00   0.00
 2026-11-05   Thu     8.00    8.00    0.00   0.00
 2026-11-06   Fri     8.00    0.50    7.50   0.00
 2026-11-07   Sat     9.00    0.00    8.00   1.00

 total               58.00   40.00   17.00   1.00

regular rate $18.0000  straight-time $1044.00  overtime premium $171.00
meal premiums 0 ($0.00)  gross $1215.00
```

The planted patterns are all recovered: four employees who worked all seven days (E017 is shown above, where Friday is overtime by the weekly rule and Saturday is seventh-day overtime and double time), five workdays over 12 hours, three missed or late meals (the three meal premiums), two overnight shifts across the 1 November time change, a biased clock at `la-dock` (every changed punch went against the employee) and a neutral one at `sd-hub`, and two bad punch rows.

The `owed` column is the gross from raw punches minus the gross from the clock's punches, for the employee-weeks spent entirely at that site. `sd-hub` shows $24.18 although its net is +0 minutes and its p-value 1.0000. The synthetic neutral clock cycles its punch offsets deterministically, so the minutes gained and lost cancel exactly over the whole export and the sign test is balanced by construction. Inside a single employee-week they do not cancel (typically +5 or -10 minutes), and the dollars depend on which bucket the shifted minutes fall in: minutes beyond the weekly or daily thresholds are paid at the overtime rate on the regular rate, and a threshold crossed by rounding also moves the regular rate and any meal premium. The $24.18 is that residue of a zero net, not evidence of bias; the verdict rests on the sign test.

## Design decisions

- **Per-minute allocation over rate formulas.** Rules walk the worked minutes in time order and hand out labels, so REG + OT + DT equals worked minutes by construction, and a minute that is already overtime by the daily rule can never be counted again by the weekly rule. The cost is a loop over minute counts per employee-week; runs are merged, so it stays cheap.
- **Real UTC minutes, local boundaries.** Durations come from UTC offsets, and the site zone only decides where workdays and night windows fall. A 22:00 to 07:00 shift on the fall-back night is 570 worked minutes after a 30-minute meal, not 510. The price is that a shift spanning a workweek boundary appears as partial minutes in two workweeks, as the law requires.
- **Held weeks instead of best guesses.** An employee-week with any punch exception, an unknown site or employee, or sites under different rule sets is excluded from the register with a reason. Paying around a gap would hide the very errors the exceptions list exists to surface.
- **Meal premiums sit beside the regular-rate pay.** The premium is one hour at the regular rate, at most one per workday, booked to the workday the shift starts in. It is paid in its own line and is not part of the regular rate itself.
- **Rounding audit with an exact test.** Only punches that were actually changed count; each is either for or against the employee. A two-sided binomial sign test (`math.comb`, no approximation) gives the p-value, and the dollar figure is the gross from raw punches minus the gross from the clock's punches, so meal and overtime thresholds crossed by the rounding are priced too.
- **"Biased" is two-sided.** The verdict is `biased` whenever the sign test gives p below 0.05, even if the clock favours employees. `SiteAudit.direction` says which way (`against`, `favour` or `even`), and a negative `owed` means paying from raw punches would pay less than the clock did. The audit table prints the against-share and the sign of `owed`, which carry the same information. Employee-weeks worked at more than one site have no per-site share of the difference, so they are counted in the register but left out of the per-site `owed` totals.
- **A meal of an hour or more splits the shift.** Shifts are runs of work segments with gaps under 60 minutes, so 4 hours, a 70-minute meal and 6 hours are two shifts, and the 6-hour one earns a `no_meal` premium although a timely meal was taken.
- **One rounding line for premiums.** Overtime and double-time premium are summed before rounding to cents, so the California result is never a cent below the FLSA result for the same punches.

## Testing

```bash
.venv/bin/python -m pytest -q
```

73 tests pass. They include hand-worked weeks with stated dollar answers (ten-hour weekdays, the seven-day week at $1,280.00, a 14-hour Monday, the night-differential regular rate of $20.4444 with a $971.11 gross, the fall-back overnight shift), meal-rule boundaries, punch validation, held weeks, the seeded export's planted patterns, the rounding audit's verdicts, and CLI output. Hypothesis checks three properties over random weeks (200 examples each): REG + OT + DT minutes equal worked minutes, one more worked minute never lowers gross (checked on shifts of at most 5 hours spaced at least 90 minutes apart, with base rates of $15 or more against a $2 night differential), and California gross is never below FLSA gross for the same punches. The gross property is restricted on purpose, and the suite pins the first exclusion with a worked example: an added minute can close a 60-minute gap to 59, merge two shifts into one that now has a compliant meal, and drop a $20.00 meal premium (`test_one_more_worked_minute_can_lower_gross_when_it_merges_shifts_and_drops_a_meal_premium`). It can also fail in principle when the night differential exceeds the base rate, because an added day minute then lowers the regular rate on a large overtime or double-time premium base; the fixtures do not cover that. The suite is offline and does not depend on the local time zone or clock.

```bash
uvx ruff check . && uvx ruff format --check .
```

## Project layout

```text
src/nopyramid/
  punches.py    CSV loader, validation, UTC minute conversion
  calendar.py   employer config, workday/workweek split, night minutes
  rules.py      REG / OT / DT allocation for ca and flsa
  rate.py       regular rate and Decimal pay
  meals.py      California meal-period rules per shift
  rounding.py   punch-rounding audit and sign test
  engine.py     validation to register pipeline, held weeks
  reports.py    register CSV, exceptions CSV, Markdown summary
  explain.py    per-day allocation table
  synth.py      seeded synthetic export (seed 23)
  cli.py        run, explain, audit-rounding, demo
tests/          pytest and Hypothesis suites
```

## License

MIT. See `LICENSE`.
