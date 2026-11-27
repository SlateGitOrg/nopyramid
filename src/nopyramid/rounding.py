"""Punch-rounding audit per site.

Every punch whose clock value differs from its raw value either favours the employee (more paid
minutes) or goes against them. Over a fair rounding rule the two are balanced, so an exact
two-sided sign test on the changed punches separates a neutral clock from a biased one. The dollar
impact prices the same week from raw punches and compares it with what the rounded punches paid.
The verdict is "biased" for a significant imbalance in either direction; ``direction`` says whether
it is against or in favour of employees. Employee-weeks spent at more than one site are left out of
the per-site dollar totals, because their difference cannot be assigned to one site.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from math import comb

from nopyramid.calendar import Employer
from nopyramid.engine import rows_from_raw, run_payroll
from nopyramid.punches import PunchException, PunchRow, to_minutes

ALPHA = 0.05


@dataclass(frozen=True)
class SiteAudit:
    site: str
    punches: int  # punches with a raw value
    changed: int
    favour: int
    against: int
    net_minutes: int  # minutes gained (+) or lost (-) by employees
    against_share: float
    p_value: float
    verdict: str  # "biased" means a significant imbalance in either direction; see ``direction``
    dollars_owed: Decimal  # raw-punch gross minus rounded-punch gross (< 0: clock favours staff)
    direction: str = "even"  # "against" or "favour" employees when biased, "even" when neutral


def sign_test_p(changed: int, against: int) -> float:
    """Exact two-sided binomial (p = 0.5) tail probability of a split at least this lopsided."""
    if changed == 0:
        return 1.0
    extreme = max(against, changed - against)
    tail = sum(comb(changed, i) for i in range(extreme, changed + 1))
    return min(1.0, 2 * tail / 2**changed)


def punch_gains(row: PunchRow) -> list[int]:
    """Minutes each rounded punch gained the employee (negative: lost), raw versus clock."""
    if row.raw_start is None or row.raw_end is None:
        return []
    start = to_minutes(row.start) - to_minutes(row.raw_start)
    end = to_minutes(row.end) - to_minutes(row.raw_end)
    if row.kind == "work":
        return [-start, end]
    return [start, -end]


def audit_rounding(
    rows: list[PunchRow],
    employer: Employer,
    load_exceptions: list[PunchException] | None = None,
) -> list[SiteAudit]:
    gains: dict[str, list[int]] = defaultdict(list)
    for row in rows:
        gains[row.site].extend(punch_gains(row))

    exceptions = load_exceptions or []
    paid = run_payroll(rows, exceptions, employer)
    raw = run_payroll(rows_from_raw(rows), exceptions, employer)
    paid_by_week = {(r.employee_id, r.week_start): r for r in paid.register}
    owed: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    for row in raw.register:
        match = paid_by_week.get((row.employee_id, row.week_start))
        # A week split across sites has no per-site share of the difference, so it is left out.
        if match is not None and len(row.sites) == 1:
            owed[row.sites[0]] += row.gross - match.gross

    audits = []
    for site in sorted(gains):
        values = gains[site]
        if not values:
            continue
        favour = sum(1 for g in values if g > 0)
        against = sum(1 for g in values if g < 0)
        changed = favour + against
        p_value = sign_test_p(changed, against)
        audits.append(
            SiteAudit(
                site=site,
                punches=len(values),
                changed=changed,
                favour=favour,
                against=against,
                net_minutes=sum(values),
                against_share=against / changed if changed else 0.0,
                p_value=p_value,
                verdict="biased" if p_value < ALPHA else "neutral",
                dollars_owed=owed[site],
                direction=(
                    "even" if p_value >= ALPHA else "against" if against > favour else "favour"
                ),
            )
        )
    return audits
