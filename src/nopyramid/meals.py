"""California meal-period rules, evaluated once per shift.

A shift is a run of worked segments whose gaps are all under 60 minutes. A first meal of at least
30 minutes must start before the end of the fifth hour worked when the shift is over 5 hours
(waivable by the employee when the shift is at most 6 hours); a second must start before the end
of the tenth hour when the shift is over 10 hours. A shift that breaks either rule earns one
premium hour; a workday earns at most one, booked to the workday the shift starts in.

A meal row of 60 minutes or more is itself a gap that ends the shift, so 4 hours, a 70-minute meal
and 6 hours are two shifts, and the second one (6 hours, no meal inside it) earns a premium even
though a timely meal was taken. That follows the shift definition above.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

MEAL_MINUTES = 30
SHIFT_GAP_MINUTES = 60
FIRST_MEAL_BY = 5 * 60
FIRST_MEAL_OVER = 5 * 60
WAIVER_MAX = 6 * 60
SECOND_MEAL_BY = 10 * 60
SECOND_MEAL_OVER = 10 * 60


@dataclass(frozen=True)
class Shift:
    start: int
    end: int
    segments: tuple[tuple[int, int], ...]

    @property
    def worked(self) -> int:
        return sum(end - start for start, end in self.segments)


@dataclass(frozen=True)
class MealFinding:
    employee_id: str
    workday: date
    shift_start: int
    reason: str  # no_meal, late_meal, no_second_meal, late_second_meal


def build_shifts(segments: list[tuple[int, int]]) -> list[Shift]:
    """Group sorted worked segments into shifts."""
    shifts: list[Shift] = []
    current: list[tuple[int, int]] = []
    for start, end in sorted(segments):
        if current and start - current[-1][1] < SHIFT_GAP_MINUTES:
            current.append((start, end))
            continue
        if current:
            shifts.append(Shift(current[0][0], current[-1][1], tuple(current)))
        current = [(start, end)]
    if current:
        shifts.append(Shift(current[0][0], current[-1][1], tuple(current)))
    return shifts


def meal_starts(shift: Shift) -> list[int]:
    """Worked minutes completed when each qualifying meal (gap of 30+ minutes) begins."""
    starts: list[int] = []
    done = 0
    for index, (start, end) in enumerate(shift.segments):
        done += end - start
        if index + 1 < len(shift.segments):
            gap = shift.segments[index + 1][0] - end
            if gap >= MEAL_MINUTES:
                starts.append(done)
    return starts


def evaluate_shift(shift: Shift, waiver: bool = False) -> str | None:
    """Return the reason a premium is owed for this shift, or None when it complies."""
    worked = shift.worked
    meals = meal_starts(shift)
    if worked > FIRST_MEAL_OVER and not (waiver and worked <= WAIVER_MAX):
        if not meals:
            return "no_meal"
        if meals[0] > FIRST_MEAL_BY:
            return "late_meal"
    if worked > SECOND_MEAL_OVER:
        if len(meals) < 2:
            return "no_second_meal"
        if meals[1] > SECOND_MEAL_BY:
            return "late_second_meal"
    return None
