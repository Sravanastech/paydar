"""Find the same real transaction read from two different files (PDF, CSV, OFX/QFX/QBO).

Fingerprints differ between formats (OFX carries a bank id, PDF and CSV word the
description differently, and dates can be the transaction or the posting day), so copies
are paired on what every format agrees on: the amount, exactly, and a date close by.
Pairing is one-to-one: two identical coffees in one file pair with two in the other,
never one with both.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

MAX_DAYS_APART = 3


@dataclass(frozen=True, slots=True)
class Row:
    """What two copies of one transaction always share."""

    amount_cents: int
    tx_date: date
    post_date: date

    def in_window(self, start: date, end: date) -> bool:
        return start <= self.tx_date <= end or start <= self.post_date <= end


def _days_apart(a: Row, b: Row) -> int:
    return min(
        abs((x - y).days) for x in (a.tx_date, a.post_date) for y in (b.tx_date, b.post_date)
    )


def pair_copies(new: Sequence[Row], existing: Sequence[Row]) -> list[tuple[int, int]]:
    """One-to-one pairs (new index, existing index): same amount, closest dates first."""
    by_amount: dict[int, list[int]] = defaultdict(list)
    for j, row in enumerate(existing):
        by_amount[row.amount_cents].append(j)
    candidates: list[tuple[int, int, int]] = []
    for i, row in enumerate(new):
        for j in by_amount.get(row.amount_cents, ()):
            gap = _days_apart(row, existing[j])
            if gap <= MAX_DAYS_APART:
                candidates.append((gap, i, j))
    candidates.sort()
    used_new: set[int] = set()
    used_existing: set[int] = set()
    pairs: list[tuple[int, int]] = []
    for _gap, i, j in candidates:
        if i in used_new or j in used_existing:
            continue
        used_new.add(i)
        used_existing.add(j)
        pairs.append((i, j))
    return pairs


def overlap(a_start: date, a_end: date, b_start: date, b_end: date) -> tuple[date, date] | None:
    """The shared date range of two statement periods, if any."""
    start, end = max(a_start, b_start), min(a_end, b_end)
    return (start, end) if start <= end else None
