"""Regular rate and gross pay for one employee-week, in Decimal.

Straight-time pay covers every worked minute at the base rate plus the night differential on the
night minutes. The regular rate is that pay divided by all hours worked. Premiums are priced on
the regular rate, so a night differential raises the overtime rate too. Nothing is rounded until a
line total is turned into cents, half-up.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, localcontext

from nopyramid.calendar import NightDifferential, night_minutes
from nopyramid.rules import DT, OT, REG, Labelled

CENT = Decimal("0.01")
RATE_PLACES = Decimal("0.0001")
MINUTES_PER_HOUR = Decimal(60)


def cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class WeekPay:
    reg_minutes: int
    ot_minutes: int
    dt_minutes: int
    night_minutes: int
    regular_rate: Decimal  # exact, not rounded
    straight_pay: Decimal  # cents
    overtime_premium: Decimal  # cents: 0.5 x RR x OT hours + 1.0 x RR x DT hours

    @property
    def worked_minutes(self) -> int:
        return self.reg_minutes + self.ot_minutes + self.dt_minutes


def price_week(
    labelled: list[Labelled],
    base_rate: Decimal,
    night: NightDifferential,
    tz_of_site,
) -> WeekPay:
    """Price allocated runs. ``tz_of_site`` maps a site name to its ZoneInfo."""
    minutes = {REG: 0, OT: 0, DT: 0}
    night_total = 0
    for run in labelled:
        minutes[run.bucket] += run.minutes
        night_total += night_minutes(run.start, run.end, tz_of_site(run.site), night)
    worked = sum(minutes.values())
    if worked == 0:
        return WeekPay(0, 0, 0, 0, base_rate, Decimal("0.00"), Decimal("0.00"))
    with localcontext() as context:
        context.prec = 50
        pay_minutes = base_rate * worked + night.amount * night_total  # dollar-minutes x 60
        straight = pay_minutes / MINUTES_PER_HOUR
        regular_rate = pay_minutes / worked
        premium_minutes = Decimal(minutes[OT]) / 2 + Decimal(minutes[DT])
        premium = regular_rate * premium_minutes / MINUTES_PER_HOUR
        return WeekPay(
            minutes[REG],
            minutes[OT],
            minutes[DT],
            night_total,
            regular_rate,
            cents(straight),
            cents(premium),
        )


def meal_premium_pay(regular_rate: Decimal, premiums: int) -> Decimal:
    """One hour at the regular rate per premium."""
    return cents(regular_rate * premiums)
