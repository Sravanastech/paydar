"""Transfer detection, direction classification, and cross-account transfer matching."""

from __future__ import annotations

import re
from collections.abc import Sequence

from paydar.ledger.models import (
    AccountClass,
    Direction,
    KindHint,
    TransferLine,
    TransferMatchResult,
)

_TRANSFER_PATTERN_RE = re.compile(
    r"\b(?:"
    r"AUTO[- ]?PAY"
    r"|PAYMENT\s+THANK\s+YOU"
    r"|PAYMENT\s*RECEIVED"
    r"|ONLINE\s+TRANSFER"
    r"|ONLINE\s+PAYMENT"
    r"|MOBILE\s+PMT"
    r"|WEB\s+PYMT"
    r"|ACH\s+PAYMENT"
    r"|E-?PAYMENT"
    r"|EPAY"
    r"|CCPYMT"
    r"|CREDIT\s+CRD"
    r"|WITHDRAWAL\s+(?:TO|FROM)\s+.*(?:SAVINGS?|CHECKING)"
    r"|DEPOSIT\s+FROM\s+.*(?:SAVINGS?|CHECKING)"
    r")\b",
    re.IGNORECASE,
)


def detect_transfer_pattern(raw_description: str) -> bool:
    """Return True if raw_description matches a common transfer/autopay pattern."""
    return _TRANSFER_PATTERN_RE.search(raw_description) is not None


def classify_direction(
    *,
    account_class: AccountClass,
    amount_cents: int,
    kind_hint: KindHint,
    is_transfer_candidate: bool,
) -> Direction:
    """Classify the cash-flow direction of a transaction line."""
    if is_transfer_candidate:
        return Direction.TRANSFER
    if account_class is AccountClass.LIABILITY and kind_hint is KindHint.PAYMENT:
        return Direction.TRANSFER
    if amount_cents == 0:
        return Direction.ADJUSTMENT
    if account_class is AccountClass.ASSET:
        return Direction.INFLOW if amount_cents > 0 else Direction.OUTFLOW
    return Direction.OUTFLOW if amount_cents > 0 else Direction.CONTRA_EXPENSE


def _has_last4_hint(a: TransferLine, b: TransferLine) -> bool:
    if a.last4 and a.last4 in b.raw_description:
        return True
    return bool(b.last4 and b.last4 in a.raw_description)


def match_transfers(
    lines: Sequence[TransferLine],
    max_days: int = 5,
) -> TransferMatchResult:
    """Match opposite-sign user_cents lines across different accounts within max_days."""
    candidate_pairs: list[tuple[int, int, int, str, str]] = []
    count = len(lines)

    for i in range(count):
        left = lines[i]
        if left.user_cents == 0:
            continue
        for j in range(i + 1, count):
            right = lines[j]
            if right.user_cents == 0:
                continue
            if not (left.is_candidate or right.is_candidate):
                continue
            if left.account_id == right.account_id:
                continue
            if left.user_cents + right.user_cents != 0:
                continue
            day_gap = abs((left.post_date - right.post_date).days)
            if day_gap > max_days:
                continue

            if left.user_cents < 0:
                out_id, in_id = left.line_id, right.line_id
            else:
                out_id, in_id = right.line_id, left.line_id

            both_candidate_rank = 0 if (left.is_candidate and right.is_candidate) else 1
            last4_rank = 0 if _has_last4_hint(left, right) else 1
            candidate_pairs.append((both_candidate_rank, last4_rank, day_gap, out_id, in_id))

    candidate_pairs.sort()

    matched_ids: set[str] = set()
    pairs: list[tuple[str, str]] = []
    for _, _, _, out_id, in_id in candidate_pairs:
        if out_id in matched_ids or in_id in matched_ids:
            continue
        matched_ids.add(out_id)
        matched_ids.add(in_id)
        pairs.append((out_id, in_id))

    unmatched = tuple(
        line.line_id for line in lines if line.is_candidate and line.line_id not in matched_ids
    )
    return TransferMatchResult(pairs=tuple(pairs), unmatched=unmatched)
