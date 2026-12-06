"""Credit arithmetic (SRS BR-M14-1, -3, -4). Pure functions, no database.

* Balance = credit sales - repayments - write-offs (+/- reversals). The cached balance
  on the account always equals the ledger sum.
* Repayments and write-offs settle the oldest outstanding sales first (FIFO). A voided
  sale is removed together with its reversal rather than settling anything.
* Aging buckets (M14-F6): 0-7, 8-30, 31-60, more than 60 days, by sale date.
* Overdue (BR-M14-3): the oldest unpaid sale is older than the settlement cycle plus the
  grace days. A NONE cycle is never overdue.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

BUCKETS = (("0-7", 0, 7), ("8-30", 8, 30), ("31-60", 31, 60), ("60+", 61, None))


@dataclass(frozen=True)
class Charge:
    """An unreversed credit sale."""

    day: date
    amount: Decimal


@dataclass(frozen=True)
class Outstanding:
    day: date
    amount: Decimal  # still unpaid of this sale


def allocate(charges: list[Charge], credits_total: Decimal) -> list[Outstanding]:
    """FIFO: what is still unpaid of each sale after ``credits_total`` of repayments and
    write-offs (oldest first)."""
    left = max(credits_total, Decimal(0))
    out = []
    for charge in sorted(charges, key=lambda c: c.day):
        settled = min(charge.amount, left)
        left -= settled
        if charge.amount - settled > 0:
            out.append(Outstanding(charge.day, charge.amount - settled))
    return out


def aging(outstanding: list[Outstanding], today: date) -> dict[str, Decimal]:
    result = {name: Decimal("0.00") for name, _, _ in BUCKETS}
    for item in outstanding:
        age = (today - item.day).days
        for name, low, high in BUCKETS:
            if age >= low and (high is None or age <= high):
                result[name] += item.amount
                break
        else:  # dated in the future: count as current
            result["0-7"] += item.amount
    return result


def due_date(oldest_unpaid: date | None, cycle_days: int | None, grace_days: int) -> date | None:
    if oldest_unpaid is None or cycle_days is None:
        return None
    return oldest_unpaid + timedelta(days=cycle_days + grace_days)


def is_overdue(
    oldest_unpaid: date | None, cycle_days: int | None, grace_days: int, today: date
) -> bool:
    due = due_date(oldest_unpaid, cycle_days, grace_days)
    return due is not None and today > due
