"""Exact integer-cent cash-flow aggregation over effective transaction lines."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import Literal

from paydar.ledger.models import (
    CashFlowSummary,
    CategorySpend,
    Direction,
    EffectiveLine,
    TransferStatus,
)
from paydar.ledger.money import user_cents


def summarise(
    lines: Iterable[EffectiveLine],
    *,
    start: date,
    end: date,
    bucketing: Literal["tx_date", "post_date"] = "tx_date",
    include_untrusted: bool = False,
) -> CashFlowSummary:
    """Aggregate cash flow in exact integer cents over [start, end]."""
    income_cents = 0
    net_spend_cents = 0
    unmatched_transfer_cents = 0
    matched_transfer_lines = 0
    untrusted_line_count = 0
    category_totals: dict[tuple[str, str], int] = {}

    for line in lines:
        bucket_date = line.tx_date if bucketing == "tx_date" else line.post_date
        if bucket_date < start or bucket_date > end:
            continue

        if not line.is_trusted:
            untrusted_line_count += 1
            if not include_untrusted:
                continue

        signed_user = user_cents(line.account_class, line.amount_cents)

        is_transfer = (
            line.direction is Direction.TRANSFER
            or line.group_key == "transfer"
            or line.category_id == "internal_transfer"
        )
        if is_transfer:
            if line.transfer_status is TransferStatus.MATCHED:
                matched_transfer_lines += 1
            else:
                unmatched_transfer_cents += signed_user
        elif line.direction is Direction.INFLOW:
            if line.group_key in ("income", "unassigned"):
                income_cents += signed_user
            else:
                # Non-income inflows (e.g. P2P Zelle/Venmo splits received back or refunds)
                # net against their category spend rather than inflating earned income.
                spend_delta = -signed_user
                net_spend_cents += spend_delta
                key = (line.category_id, line.group_key)
                category_totals[key] = category_totals.get(key, 0) + spend_delta
        elif line.direction in (Direction.OUTFLOW, Direction.CONTRA_EXPENSE):
            spend_delta = -signed_user
            net_spend_cents += spend_delta
            key = (line.category_id, line.group_key)
            category_totals[key] = category_totals.get(key, 0) + spend_delta

    by_category = tuple(
        CategorySpend(category_id=cat_id, group_key=grp_key, net_spend_cents=spend)
        for (cat_id, grp_key), spend in sorted(
            category_totals.items(),
            key=lambda item: (-item[1], item[0][1], item[0][0]),
        )
    )

    return CashFlowSummary(
        income_cents=income_cents,
        net_spend_cents=net_spend_cents,
        unmatched_transfer_cents=unmatched_transfer_cents,
        to_savings_cents=income_cents - net_spend_cents,
        matched_transfer_lines=matched_transfer_lines,
        untrusted_line_count=untrusted_line_count,
        includes_untrusted=include_untrusted,
        by_category=by_category,
    )
