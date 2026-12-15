"""Balance at the end of a day, walked back from the statement that covers it."""

from __future__ import annotations

from datetime import date

from paydar.ledger.day_balance import Period, balance_on, value_in_month

_JUNE = Period("2026-06-01", "2026-06-30", 100_000, trusted=True)
_JULY = Period("2026-07-01", "2026-07-31", 80_000, trusted=True)
_ROWS = [
    ("2026-06-10", -5_000),
    ("2026-06-29", -2_000),
    ("2026-06-30", 1_000),
    ("2026-07-15", -20_000),
]


def test_walks_back_from_the_closing_balance() -> None:
    assert balance_on(date(2026, 6, 28), [_JUNE, _JULY], _ROWS) == 101_000
    assert balance_on(date(2026, 6, 30), [_JUNE, _JULY], _ROWS) == 100_000
    assert balance_on(date(2026, 7, 28), [_JUNE, _JULY], _ROWS) == 80_000


def test_unknown_when_no_statement_covers_the_day() -> None:
    assert balance_on(date(2026, 8, 28), [_JUNE, _JULY], _ROWS) is None
    no_balance = Period("2026-08-01", "2026-08-31", None, trusted=True)
    assert balance_on(date(2026, 8, 28), [no_balance], _ROWS) is None


def test_a_statement_whose_math_held_wins() -> None:
    off = Period("2026-06-01", "2026-06-30", 999_999, trusted=False)
    assert balance_on(date(2026, 6, 28), [off, _JUNE], _ROWS) == 101_000
    assert balance_on(date(2026, 6, 28), [off], _ROWS) == 1_000_999


def test_overlapping_statements_use_the_one_that_ends_soonest() -> None:
    mid = Period("2026-06-15", "2026-07-14", 90_000, trusted=True)
    rows = [*_ROWS, ("2026-07-10", -3_000)]
    assert balance_on(date(2026, 6, 28), [mid, _JUNE], rows) == 101_000
    assert balance_on(date(2026, 7, 5), [mid, _JULY], rows) == 93_000


def test_an_investment_value_is_the_statement_that_ends_in_the_month() -> None:
    periods = [
        Period("2026-09-15", "2026-12-15", 150_000, True),
        Period("2026-06-01", "2026-06-30", 90_000, True),
    ]
    assert value_in_month(date(2026, 12, 31), periods) == 150_000
    assert value_in_month(date(2026, 12, 1), periods) == 150_000
    assert value_in_month(date(2026, 10, 31), periods) is None  # never made up
    assert value_in_month(date(2026, 6, 28), periods) == 90_000
