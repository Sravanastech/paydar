"""Investment statements reconcile on positions plus cash, not on activity."""

from __future__ import annotations

import pytest
from paydar.ledger.models import ReconStatus
from paydar.ledger.reconcile import reconcile_positions


@pytest.mark.parametrize(
    ("closing", "values", "status", "delta"),
    [
        (1_100_050, [1_000_050, 100_000], ReconStatus.RECONCILED, 0),
        (1_100_052, [1_000_050, 100_000], ReconStatus.RECONCILED, 2),  # rounding, 2 lines
        (1_100_053, [1_000_050, 100_000], ReconStatus.MISMATCH, 3),
        (900_000, [1_000_050, 100_000], ReconStatus.MISMATCH, -200_050),
    ],
)
def test_positions_add_up_to_the_value(
    closing: int, values: list[int], status: ReconStatus, delta: int
) -> None:
    result = reconcile_positions(closing, values)
    assert (result.status, result.delta_cents) == (status, delta)


def test_unknown_without_a_value_or_positions() -> None:
    assert reconcile_positions(None, [1]).status is ReconStatus.PENDING
    assert reconcile_positions(5, []).status is ReconStatus.PENDING
