"""PDF account type: investment and retirement wording, before checking and savings."""

from __future__ import annotations

import pytest
from paydar_parser.pdf_parser import _detect_account_type


@pytest.mark.parametrize(
    ("header", "institution", "expected"),
    [
        ("INVESTMENT REPORT July 1, 2026 - July 31, 2026", "fidelity", "brokerage"),
        ("Brokerage Account  Beginning Account Value", "fidelity", "brokerage"),
        ("Robinhood Securities, LLC  Portfolio Value", "pdf_generic", "brokerage"),
        ("INVESTMENT REPORT  ROTH IRA", "fidelity", "retirement"),
        ("Retirement Savings Statement  401(k) Plan", "fidelity", "retirement"),
        ("Portfolio Value  Traditional IRA", "pdf_generic", "retirement"),
        # Card and loan wording still wins; plain bank wording is unchanged.
        ("Credit Card Statement  New Balance  Portfolio Value", "fidelity", "credit_card"),
        ("Checking Account Summary", "chase", "checking"),
        ("Savings Account Summary  401K LOAN payment", "chase", "savings"),
    ],
)
def test_investment_wording_sets_the_type(header: str, institution: str, expected: str) -> None:
    account_type, source = _detect_account_type(header, institution)
    assert (account_type, source) == (expected, "detected")
