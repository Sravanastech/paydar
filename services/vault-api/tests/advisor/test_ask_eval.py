"""Ask Paydar eval gate: every golden question must pick exactly the right rows and total.

The golden set lives in evals/ask/golden.json. Add a case whenever an answer was wrong.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from paydar.advisor.nl_query import match_transactions_nl
from paydar.advisor.transactions import TransactionView

_GOLDEN = Path(__file__).resolve().parents[4] / "evals/ask/golden.json"
_DATA: dict[str, Any] = json.loads(_GOLDEN.read_text(encoding="utf-8"))


def _ledger() -> list[TransactionView]:
    return [
        TransactionView(
            tx_id=row["id"],
            account_id="acct",
            account_label="Checking",
            tx_date=row["date"],
            post_date=row["date"],
            raw_description=row["desc"],
            normalized_merchant=row["merchant"],
            amount_cents=row["cents"],
            user_amount_cents=row["cents"],
            category_id=row["cat"],
            category_name=row["cat"],
            direction="inflow" if row["cents"] > 0 else "outflow",
            needs_review=False,
            is_reimbursable=False,
            note=None,
        )
        for row in _DATA["ledger"]
    ]


@pytest.mark.parametrize("case", _DATA["cases"], ids=lambda c: c["q"])
def test_golden_question(case: dict[str, Any]) -> None:
    match = match_transactions_nl(_ledger(), case["q"])
    assert match is not None, "no answer"
    assert sorted(t.tx_id for t in match.transactions) == sorted(case["rows"])
    assert match.total_spent_cents == case["spent"]
