"""Deterministic statement reconciliation in exact integer cents."""

from __future__ import annotations

from paydar.ledger.models import ReconResult, ReconStatus, StatementFacts, TxStatus


def reconcile(facts: StatementFacts) -> ReconResult:
    """Reconcile a statement's posted rows against its opening and closing balances.

    Only POSTED rows are included. Both ASSET and LIABILITY statements store rows
    in account perspective (positive increases the reported balance).
    """
    if facts.opening_cents is None or facts.closing_cents is None:
        return ReconResult(status=ReconStatus.PENDING)

    posted_sum = sum(row.amount_cents for row in facts.rows if row.status is TxStatus.POSTED)
    computed_cents = facts.opening_cents + posted_sum
    delta_cents = facts.closing_cents - computed_cents
    status = ReconStatus.RECONCILED if delta_cents == 0 else ReconStatus.MISMATCH
    return ReconResult(
        status=status,
        expected_cents=facts.closing_cents,
        computed_cents=computed_cents,
        delta_cents=delta_cents,
    )
