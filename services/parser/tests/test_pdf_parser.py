"""Tests for the PDF statement parser (checking, credit card, wrapped lines, rollover, encryption)."""

from __future__ import annotations

import hashlib
import io
from datetime import date
from pathlib import Path

import pytest
from paydar_contracts.parse import ParseError, ParseResult
from paydar_parser.pdf_parser import (
    PdfPasswordInvalid,
    PdfPasswordRequired,
    parse_pdf,
)
from paydar_parser.worker import parse_file
from pypdf import PdfReader, PdfWriter
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas


def _build_pdf(pages: list[list[str]]) -> bytes:
    """Render lines of text across one or more pages into a real PDF."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    for page_lines in pages:
        y = 750
        c.setFont("Helvetica", 10)
        for line in page_lines:
            c.drawString(50, y, line)
            y -= 16
        c.showPage()
    c.save()
    return buf.getvalue()


def _encrypt_pdf(pdf_bytes: bytes, password: str) -> bytes:
    reader = PdfReader(io.BytesIO(pdf_bytes))
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    writer.encrypt(password)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_checking_statement_pdf_exact_reconciliation(tmp_path: Path) -> None:
    pdf_bytes = _build_pdf(
        [
            [
                "SynthBank Checking Statement",
                "Account Number: XXXX-4821",
                "Statement Period: 07/01/2026 - 07/31/2026",
                "Opening Balance: $1,500.00",
                "Closing Balance: $2,360.25",
                "Date Description Amount",
                "07/01/2026 ACME CORP DIRECT DEPOSIT $2,500.00",
                "07/03/2026 METRO APARTMENTS RENT -$1,450.00",
                "07/12/2026 WHOLE FOODS MARKET ($124.75)",
                "07/19/2026 BLUE BOTTLE COFFEE -$15.00",
                "07/25/2026 ATM FEE -$50.00",
                "Page 1 of 1",
            ]
        ]
    )
    pdf_path = tmp_path / "synthbank_checking_2026_07.pdf"
    pdf_path.write_bytes(pdf_bytes)
    sha = hashlib.sha256(pdf_bytes).hexdigest()

    result = parse_file(pdf_path, job_id="chk-pdf-1", expected_sha256=sha)
    assert isinstance(result, ParseResult), f"Unexpected error: {result}"
    assert result.parser_id == "pdf_v1"
    assert result.file_format == "pdf"
    assert result.file_sha256 == sha
    assert len(result.statements) == 1

    stmt = result.statements[0]
    assert stmt.account_hint.institution_key == "synthbank"
    assert stmt.account_hint.account_type == "checking"
    assert stmt.account_hint.last4 == "4821"
    assert stmt.period_start == date(2026, 7, 1)
    assert stmt.period_end == date(2026, 7, 31)
    assert stmt.opening_balance_cents == 150000
    assert stmt.closing_balance_cents == 236025
    assert stmt.balance_source == "statement"
    assert len(stmt.rows) == 5

    assert [r.amount_cents for r in stmt.rows] == [250000, -145000, -12475, -1500, -5000]
    assert stmt.rows[4].kind_hint == "fee"
    assert stmt.opening_balance_cents + sum(r.amount_cents for r in stmt.rows) == (
        stmt.closing_balance_cents
    )


def test_credit_card_pdf_wrapped_description_and_year_rollover(tmp_path: Path) -> None:
    pdf_bytes = _build_pdf(
        [
            [
                "Chase Sapphire Preferred Credit Card",
                "Card Ending in 9012",
                "Opening/Closing Date 12/15/25 - 01/14/26",
                "Previous Balance: $500.00",
                "New Balance: $415.40",
                "Minimum Payment Due: $35.00",
                "Payments and Credits",
                "12/20 PAYMENT THANK YOU - WEB -$400.00",
                "12/28 AMAZON MARKETPLACE REFUND 25.00 CR",
                "Purchases",
                "12/29 DELTA AIR LINES 00623456789 $215.90",
                "ATLANTA GA PASSENGER TICKET",
                "01/03 TRADER JOES #104 SAN FRANCISCO $84.50",
                "01/10 INTEREST CHARGE ON PURCHASES $40.00",
                "Page 1 of 1",
            ]
        ]
    )
    pdf_path = tmp_path / "chase_cc_rollover.pdf"
    pdf_path.write_bytes(pdf_bytes)

    result = parse_file(pdf_path, job_id="cc-pdf-1")
    assert isinstance(result, ParseResult), f"Unexpected error: {result}"
    assert result.parser_id == "pdf_v1"
    assert result.file_format == "pdf"
    assert len(result.statements) == 1

    stmt = result.statements[0]
    assert stmt.account_hint.institution_key == "chase"
    assert stmt.account_hint.account_type == "credit_card"
    assert stmt.account_hint.last4 == "9012"
    assert stmt.period_start == date(2025, 12, 15)
    assert stmt.period_end == date(2026, 1, 14)
    assert stmt.opening_balance_cents == 50000
    assert stmt.closing_balance_cents == 41540
    assert stmt.balance_source == "statement"
    assert len(stmt.rows) == 5

    # Verify Dec -> Jan year rollover
    assert [r.post_date for r in stmt.rows] == [
        date(2025, 12, 20),
        date(2025, 12, 28),
        date(2025, 12, 29),
        date(2026, 1, 3),
        date(2026, 1, 10),
    ]
    # Verify wrapped description merged onto Delta Air Lines transaction
    assert stmt.rows[2].raw_description == (
        "DELTA AIR LINES 00623456789 ATLANTA GA PASSENGER TICKET"
    )
    # Verify credit-card sign convention: purchases/interest +, payments/credits -
    assert [r.amount_cents for r in stmt.rows] == [-40000, -2500, 21590, 8450, 4000]
    assert stmt.rows[0].kind_hint == "payment"
    assert stmt.rows[1].kind_hint == "refund"
    assert stmt.rows[2].kind_hint == "purchase"
    assert stmt.rows[4].kind_hint == "interest"
    assert stmt.opening_balance_cents + sum(r.amount_cents for r in stmt.rows) == (
        stmt.closing_balance_cents
    )


def test_password_protected_pdf_worker_and_direct_api(tmp_path: Path) -> None:
    raw_pdf = _build_pdf(
        [
            [
                "Bank of America Savings Statement",
                "Account # ****7788",
                "Statement Period: 2026-06-01 to 2026-06-30",
                "Beginning Balance: $1,000.00",
                "Ending Balance: $1,255.50",
                "2026-06-05 ONLINE TRANSFER FROM CHECKING $250.00",
                "2026-06-30 MONTHLY INTEREST PAID $5.50",
            ]
        ]
    )
    correct_pw = "vault-pass-42"
    wrong_pw = "wrong-password"
    enc_pdf = _encrypt_pdf(raw_pdf, correct_pw)
    enc_path = tmp_path / "bofa_encrypted.pdf"
    enc_path.write_bytes(enc_pdf)
    sha = hashlib.sha256(enc_pdf).hexdigest()

    # No password -> needs_password
    no_pw_res = parse_file(enc_path, job_id="enc-1")
    assert isinstance(no_pw_res, ParseError)
    assert no_pw_res.error_code == "needs_password"

    with pytest.raises(PdfPasswordRequired):
        parse_pdf(enc_pdf, job_id="enc-direct-1", file_sha256=sha, password=None)

    # Wrong password -> parse_failed
    bad_pw_res = parse_file(enc_path, job_id="enc-2", password=wrong_pw)
    assert isinstance(bad_pw_res, ParseError)
    assert bad_pw_res.error_code == "parse_failed"

    with pytest.raises(PdfPasswordInvalid):
        parse_pdf(enc_pdf, job_id="enc-direct-2", file_sha256=sha, password=wrong_pw)

    # Correct password -> ParseResult with exact cent reconciliation
    ok_res = parse_file(enc_path, job_id="enc-3", password=correct_pw)
    assert isinstance(ok_res, ParseResult), f"Unexpected error: {ok_res}"
    stmt = ok_res.statements[0]
    assert stmt.account_hint.institution_key == "bofa"
    assert stmt.account_hint.account_type == "savings"
    assert stmt.account_hint.last4 == "7788"
    assert stmt.opening_balance_cents == 100000
    assert stmt.closing_balance_cents == 125550
    assert stmt.opening_balance_cents + sum(r.amount_cents for r in stmt.rows) == (
        stmt.closing_balance_cents
    )
