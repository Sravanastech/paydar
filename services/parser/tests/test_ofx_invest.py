"""Investment OFX: positions + cash make the value; only cash events become rows."""

from __future__ import annotations

from pathlib import Path

import pytest
from paydar_parser.ofx import parse_ofx

_REPO = Path(__file__).resolve().parents[3]
_FIX = _REPO / "services/parser/tests/data/synthbroker-2026-07.qfx"


def _parse(data: bytes) -> object:
    return parse_ofx(data, job_id="j", file_sha256="0" * 64, name_hint="x.qfx")


def test_positions_cash_and_cash_events() -> None:
    (stmt,) = _parse(_FIX.read_bytes()).statements  # type: ignore[attr-defined]
    assert (stmt.account_hint.account_type, stmt.account_hint.last4) == ("brokerage", "4321")
    assert [
        (h.symbol, h.security_type, h.quantity, h.market_value_cents) for h in stmt.holdings
    ] == [
        ("EXMP", "stock", "15", 281_135),  # 2811.3525 rounds half-even to the cent
        ("EXTMX", "fund", "40.0512", 320_730),
        (None, "cash", "109.84", 10_984),
    ]
    assert stmt.closing_balance_cents == 612_849 == sum(h.market_value_cents for h in stmt.holdings)
    assert [(r.post_date.isoformat(), r.amount_cents, r.kind_hint) for r in stmt.rows] == [
        ("2026-07-02", 100_000, "other"),
        ("2026-07-15", 1_234, "interest"),
        ("2026-07-31", -250, "fee"),
    ]
    assert "Dividend EXMP" in [r.raw_description for r in stmt.rows]


def test_a_401k_block_makes_a_retirement_account() -> None:
    data = _FIX.read_bytes().replace(b"<INVBAL>", b"<INV401KBAL><TOTAL>1</INV401KBAL><INVBAL>")
    (stmt,) = _parse(data).statements  # type: ignore[attr-defined]
    assert stmt.account_hint.account_type == "retirement"


def test_bad_numbers_are_refused_not_guessed() -> None:
    data = _FIX.read_bytes().replace(b"<MKTVAL>3207.30", b"<MKTVAL>NaN")
    with pytest.raises(ValueError, match="Invalid number"):
        _parse(data)


def test_bank_files_still_parse_without_holdings() -> None:
    bank = _REPO / "fixtures/synthetic/synthbank/checking/2026-07.ofx"
    (stmt,) = _parse(bank.read_bytes()).statements  # type: ignore[attr-defined]
    assert stmt.holdings == []
    assert stmt.account_hint.account_type == "checking"


def test_a_reversed_dividend_takes_money_away() -> None:
    data = _FIX.read_bytes().replace(
        b"<INCOMETYPE>DIV<TOTAL>12.34", b"<INCOMETYPE>DIV<TOTAL>-12.34"
    )
    (stmt,) = _parse(data).statements  # type: ignore[attr-defined]
    assert [r.amount_cents for r in stmt.rows if r.kind_hint == "interest"] == [-1_234]


def test_a_short_position_is_a_negative_holding() -> None:
    data = _FIX.read_bytes().replace(b"<POSTYPE>LONG<UNITS>15", b"<POSTYPE>SHORT<UNITS>15")
    (stmt,) = _parse(data).statements  # type: ignore[attr-defined]
    exmp = next(h for h in stmt.holdings if h.symbol == "EXMP")
    assert (exmp.quantity, exmp.market_value_cents) == ("-15", -281_135)


def test_the_value_is_worked_out_from_positions_not_printed() -> None:
    (stmt,) = _parse(_FIX.read_bytes()).statements  # type: ignore[attr-defined]
    assert stmt.balance_source == "running_balance"
