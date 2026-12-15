"""An account's balance at the end of a given day, from a statement whose period covers it."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True, slots=True)
class Period:
    """One statement of an account: its dates, closing balance and whether its math held."""

    period_start: str
    period_end: str
    closing_cents: int | None
    trusted: bool


def balance_on(
    day: date, periods: Sequence[Period], posted: Sequence[tuple[str, int]]
) -> int | None:
    """Balance at the end of ``day``, or None when no statement with a balance covers it.

    ``posted`` holds every posted row of the account as (post_date, amount_cents), in account
    perspective (positive raises the reported balance, for assets and liabilities alike).
    The covering statement's closing balance is walked back over the rows after ``day``.
    A statement whose math held is preferred; among equals, the one that ends soonest.
    """
    iso = day.isoformat()
    covering = [
        p for p in periods if p.closing_cents is not None and p.period_start <= iso <= p.period_end
    ]
    if not covering:
        return None
    best = min(covering, key=lambda p: (not p.trusted, p.period_end))
    assert best.closing_cents is not None  # noqa: S101  (filtered above)
    later = sum(amount for on, amount in posted if iso < on <= best.period_end)
    return best.closing_cents - later
