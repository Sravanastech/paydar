"""Exact integer-cent money parsing, formatting, and sign-perspective helpers."""

from __future__ import annotations

import re

from paydar.ledger.models import AccountClass, AmountParseError

_CENTS_PER_DOLLAR = 100
_AMOUNT_RE = re.compile(
    r"^(?:"
    r"\(\s*\$?\s*(?P<p_num>(?:\d{1,3}(?:,\d{3})*|\d+)(?:\.\d{1,2})?|\.\d{1,2})\s*\)"
    r"|"
    r"(?P<sign1>[+-])?\s*\$?\s*(?P<sign2>[+-])?\s*"
    r"(?P<num>(?:\d{1,3}(?:,\d{3})*|\d+)(?:\.\d{1,2})?|\.\d{1,2})"
    r")$"
)


def parse_amount(text: str) -> int:
    """Parse a currency string into exact integer cents.

    Accepts formats such as "$1,234.56", "(1,234.56)", "($1,234.56)", "-45.2",
    "100", and ".50". Raises TypeError for non-str inputs and AmountParseError
    for empty, sub-cent (>2 decimal digits), or malformed strings.
    """
    if not isinstance(text, str):
        raise TypeError(f"Expected str, got {type(text).__name__}")

    stripped = text.strip()
    if not stripped:
        raise AmountParseError("Empty amount string")

    match = _AMOUNT_RE.match(stripped)
    if match is None:
        raise AmountParseError(f"Invalid currency amount: {text!r}")

    p_num = match.group("p_num")
    if p_num is not None:
        negative = True
        num_str = p_num
    else:
        sign1 = match.group("sign1")
        sign2 = match.group("sign2")
        if sign1 is not None and sign2 is not None:
            raise AmountParseError(f"Conflicting signs in amount: {text!r}")
        negative = (sign1 == "-") or (sign2 == "-")
        num_str = match.group("num")

    cleaned = num_str.replace(",", "")
    if "." in cleaned:
        whole_str, frac_str = cleaned.split(".", 1)
        dollars = int(whole_str) if whole_str else 0
        cents_part = int(frac_str.ljust(2, "0"))
    else:
        dollars = int(cleaned)
        cents_part = 0

    total = dollars * _CENTS_PER_DOLLAR + cents_part
    return -total if negative else total


def format_cents(cents: int) -> str:
    """Format exact integer cents as a US dollar string (e.g. -$1,234.56)."""
    if isinstance(cents, bool) or not isinstance(cents, int):
        raise TypeError(f"Expected int cents, got {type(cents).__name__}")

    negative = cents < 0
    dollars, remainder = divmod(abs(cents), _CENTS_PER_DOLLAR)
    prefix = "-$" if negative else "$"
    return f"{prefix}{dollars:,}.{remainder:02d}"


def user_cents(account_class: AccountClass, amount_cents: int) -> int:
    """Convert account-perspective cents into user cash-flow perspective cents.

    For ASSET accounts, positive increases balance (inflow) -> unchanged.
    For LIABILITY accounts, positive increases debt (purchase) -> negated so
    purchases are negative user cash flow and refunds/credits are positive.
    """
    if account_class is AccountClass.ASSET:
        return amount_cents
    return -amount_cents
