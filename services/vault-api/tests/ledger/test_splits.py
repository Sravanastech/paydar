"""Split invariant (Hypothesis) and split-aware cash flow for paydar.ledger."""

from __future__ import annotations

from datetime import date

import pytest
from hypothesis import given
from hypothesis import strategies as st
from paydar.ledger.cashflow import summarise
from paydar.ledger.models import (
    AccountClass,
    Direction,
    EffectiveLine,
    SplitError,
    TransferStatus,
    TxStatus,
)
from paydar.ledger.splits import SplitLine, validate_splits

_NONZERO = st.integers(min_value=-10_000_000, max_value=10_000_000).filter(lambda v: v != 0)


@given(parts=st.lists(_NONZERO, min_size=2, max_size=8), delta=st.integers(-500, 500))
def test_split_sum_must_equal_parent(parts: list[int], delta: int) -> None:
    parent = sum(parts) + delta
    same_sign = parent != 0 and all((p > 0) == (parent > 0) for p in parts)
    if delta == 0 and same_sign:
        validate_splits(parent, parts)
    else:
        with pytest.raises(SplitError):
            validate_splits(parent, parts)


@given(parent=_NONZERO)
def test_split_requires_at_least_two_parts(parent: int) -> None:
    with pytest.raises(SplitError):
        validate_splits(parent, [parent])
    with pytest.raises(SplitError):
        validate_splits(parent, [])


def _line(
    tx_id: str,
    category_id: str,
    group_key: str,
    amount_cents: int,
    direction: Direction = Direction.OUTFLOW,
) -> EffectiveLine:
    return EffectiveLine(
        tx_id=tx_id,
        split_id=None,
        account_class=AccountClass.ASSET,
        status=TxStatus.POSTED,
        tx_date=date(2026, 11, 5),
        post_date=date(2026, 11, 5),
        category_id=category_id,
        group_key=group_key,
        direction=direction,
        transfer_status=TransferStatus.N_A,
        amount_cents=amount_cents,
    )


def test_cashflow_uses_split_categories() -> None:
    # Checking outflow of $100.00 at a big-box store: $70 groceries + $30 dining.
    lines = [_line("t1", "shopping_lifestyle", "wants", -10_000)]
    splits = {
        "t1": (
            SplitLine(
                split_id="s1", category_id="groceries", group_key="needs", amount_cents=-7_000
            ),
            SplitLine(
                split_id="s2",
                category_id="restaurants_dining",
                group_key="wants",
                amount_cents=-3_000,
            ),
        )
    }
    out = summarise(lines, start=date(2026, 11, 1), end=date(2026, 11, 30), splits=splits)
    by_cat = {c.category_id: c.net_spend_cents for c in out.by_category}
    assert by_cat == {"groceries": 7_000, "restaurants_dining": 3_000}
    assert out.net_spend_cents == 10_000

    # Without splits the parent category is used, unchanged behaviour.
    plain = summarise(lines, start=date(2026, 11, 1), end=date(2026, 11, 30))
    assert {c.category_id for c in plain.by_category} == {"shopping_lifestyle"}


def test_split_of_transfer_stays_out_of_spend() -> None:
    lines = [_line("t1", "internal_transfer", "transfer", -10_000, Direction.TRANSFER)]
    splits = {
        "t1": (
            SplitLine(
                split_id="s1", category_id="groceries", group_key="needs", amount_cents=-5_000
            ),
            SplitLine(
                split_id="s2", category_id="groceries", group_key="needs", amount_cents=-5_000
            ),
        )
    }
    out = summarise(lines, start=date(2026, 11, 1), end=date(2026, 11, 30), splits=splits)
    assert out.by_category == ()
    assert out.net_spend_cents == 0
