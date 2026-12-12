"""Pure transaction-split invariant and expansion of split parents into split lines."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace

from paydar.ledger.models import EffectiveLine, SplitError

_MIN_SPLITS = 2


@dataclass(frozen=True, slots=True)
class SplitLine:
    """One categorised part of a split transaction, in the parent's account-perspective cents."""

    split_id: str
    category_id: str
    group_key: str
    amount_cents: int


def validate_splits(parent_amount_cents: int, amounts: Sequence[int]) -> None:
    """Reject splits unless there are 2+, each shares the parent's sign, and they sum exactly."""
    if len(amounts) < _MIN_SPLITS:
        msg = f"A split needs at least {_MIN_SPLITS} parts"
        raise SplitError(msg)
    if parent_amount_cents == 0:
        raise SplitError("A zero-amount transaction cannot be split")
    parent_positive = parent_amount_cents > 0
    for amount in amounts:
        if amount == 0 or (amount > 0) != parent_positive:
            raise SplitError("Every split must have the same sign as the transaction")
    total = sum(amounts)
    if total != parent_amount_cents:
        msg = f"Splits sum to {total} cents, transaction is {parent_amount_cents} cents"
        raise SplitError(msg)


def expand_splits(
    lines: Iterable[EffectiveLine],
    splits: Mapping[str, Sequence[SplitLine]],
) -> Iterator[EffectiveLine]:
    """Yield lines, replacing each split parent with one line per split category."""
    for line in lines:
        parts = splits.get(line.tx_id) if line.split_id is None else None
        if not parts:
            yield line
            continue
        for part in parts:
            yield replace(
                line,
                split_id=part.split_id,
                category_id=part.category_id,
                group_key=part.group_key,
                amount_cents=part.amount_cents,
            )
