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


# --- SoFi Bank layout (synthetic; mirrors shape only) -----------------------------------------

_SOFI_BANK_PAGES = [
    [
        "Your Account Summary Account Number",
        "PAT EXAMPLE 10001 SoFi Money 123456789012",
        "Member Since Apr 01, 2020 Statement Period",
        "Nov 1, 2026 - Nov 30, 2026",
        "Current Balance Interest Paid1 Annual Percentage Yield Earned2",
        "$1,240.10 $1.10 1.00%",
        "As of Nov 30, 2026",
        "Beginning Balance Year-to-date Interest Paid1",
        "$500.00 $9.90",
        "As of Nov 1, 2026",
        "Transaction Details",
        "Running balance",
        "DATE TYPE DESCRIPTION AMOUNT BALANCE",
        "Nov 3, 2026 Direct Deposit ACME PAYROLL $2,000.00 $2,500.00",
        "Transaction ID: 100-200300400",
        "Nov 10, 2026 Direct Payment Payment to CARD SERVICES -$1,261.00 $1,239.00",
        "Transaction ID: 100-200300401",
        "Nov 30, 2026 Interest Earned Interest earned $1.10 $1,240.10",
        "Transaction ID: 100-2",
    ]
]


def test_sofi_bank_statement_parses_as_checking_and_reconciles() -> None:
    result = parse_pdf(_build_pdf(_SOFI_BANK_PAGES), job_id="j", file_sha256="a" * 64)
    assert len(result.statements) == 1
    stmt = result.statements[0]
    assert stmt.account_hint.institution_key == "sofi"
    assert stmt.account_hint.account_type == "checking"
    assert stmt.account_hint.type_source == "detected"
    assert stmt.period_start == date(2026, 11, 1)
    assert stmt.period_end == date(2026, 11, 30)
    assert stmt.opening_balance_cents == 50_000
    assert stmt.closing_balance_cents == 124_010
    assert [r.amount_cents for r in stmt.rows] == [200_000, -126_100, 110]
    assert [r.post_date for r in stmt.rows] == [
        date(2026, 11, 3),
        date(2026, 11, 10),
        date(2026, 11, 30),
    ]
    assert all("Transaction ID" not in r.raw_description for r in stmt.rows)
    assert stmt.opening_balance_cents + sum(r.amount_cents for r in stmt.rows) == (
        stmt.closing_balance_cents
    )


def test_sofi_loan_statement_stays_a_loan() -> None:
    pdf = _build_pdf(
        [
            [
                "SoFi Personal Loan Statement",
                "Loan Number: 99887766",
                "Statement Period: 11/01/2026 - 11/30/2026",
                "Principal Balance: $10,000.00",
                "11/05/2026 PAYMENT RECEIVED -$500.00",
            ]
        ]
    )
    stmt = parse_pdf(pdf, job_id="j", file_sha256="b" * 64).statements[0]
    assert stmt.account_hint.institution_key == "sofi"
    assert stmt.account_hint.account_type == "loan"
    assert stmt.account_hint.type_source == "detected"


def test_unknown_bank_without_type_words_is_flagged_as_default_guess() -> None:
    pdf = _build_pdf(
        [
            [
                "Example Mutual Statement",
                "Statement Period: 11/01/2026 - 11/30/2026",
                "Opening Balance: $100.00",
                "Closing Balance: $90.00",
                "11/05/2026 COFFEE SHOP -$10.00",
            ]
        ]
    )
    stmt = parse_pdf(pdf, job_id="j", file_sha256="c" * 64).statements[0]
    assert stmt.account_hint.account_type == "checking"
    assert stmt.account_hint.type_source == "default"


# --- Layout fixes found by the import audit (synthetic, shape-only) ---------------------------


def _one(pages: list[list[str]]) -> object:
    result = parse_pdf(_build_pdf(pages), job_id="j", file_sha256="d" * 64)
    assert len(result.statements) == 1
    return result.statements[0]


def _reconciles(stmt: object) -> bool:
    net = sum(r.amount_cents for r in stmt.rows)  # type: ignore[attr-defined]
    return stmt.opening_balance_cents + net == stmt.closing_balance_cents  # type: ignore[attr-defined]


def test_cr_suffix_does_not_bleed_across_lines_into_credit_limit() -> None:
    stmt = _one(
        [
            [
                "Citi Costco Anywhere Visa Card Statement",
                "Account number ending in: 2757",
                "Billing Period: 11/10/26-12/08/26",
                "Previous balance $200.00",
                "Payments -$200.00",
                "Purchases +$75.00",
                "New balance $75.00",
                "Credit Limit $9,000",
                "Payments, Credits and Adjustments",
                "11/15 AUTOPAY PAYMENT, THANK YOU -$200.00",
                "Standard Purchases",
                "11/20 11/21 COSTCO WHSE #0001 SPRINGFIELD $75.00",
            ]
        ]
    )
    assert stmt.closing_balance_cents == 7_500
    assert _reconciles(stmt)


def test_wells_card_ending_column_purchases_and_undated_interest() -> None:
    stmt = _one(
        [
            [
                "WELLS FARGO AUTOGRAPH CARD",
                "Account ending in 4242",
                "Statement Period 10/10/2026 to 11/09/2026",
                "Account Summary",
                "Previous Balance $100.00",
                "- Payments $100.00",
                "+ Purchases, Balance Transfers & Other Charges $61.23",
                "+ Interest Charged $1.23",
                "= New Balance $62.46",
                "Transactions",
                "Payments",
                "10/15 10/15 F1234567 ONLINE ACH PAYMENT THANK YOU 100.00",
                "TOTAL PAYMENTS FOR THIS PERIOD $100.00",
                "Purchases, Balance Transfers & Other Charges",
                "4242 10/20 10/21 P1234567 GROCERY STORE SPRINGFIELD 50.00",
                "4242 10/22 10/23 P7654321 COFFEE SHOP SPRINGFIELD 10.00",
                "TOTAL PURCHASES, BALANCE TRANSFERS & OTHER CHARGES FOR THIS PERIOD $60.00",
                "Fees Charged",
                "TOTAL FEES CHARGED FOR THIS PERIOD $0.00",
                "Interest Charged",
                "INTEREST CHARGE ON PURCHASES 1.23",
                "INTEREST CHARGE ON CASH ADVANCES 0.00",
                "TOTAL INTEREST CHARGED FOR THIS PERIOD $1.23",
            ]
        ]
    )
    # The summary above says $61.23 of charges but rows list $60.00: keep it honest.
    amounts = sorted(r.amount_cents for r in stmt.rows)
    assert amounts == [-10_000, 123, 1_000, 5_000]
    assert stmt.opening_balance_cents == 10_000


def test_loan_starting_balance_and_principal_interest_split() -> None:
    stmt = _one(
        [
            [
                "SoFi Personal Loan",
                "Statement Date 11/30/2026",
                "Statement Period: 11/01/2026 - 11/30/2026",
                "Loan Balance $9,100.00",
                "Starting Balance $10,000.00 $12,000.00 $15,000.00",
                "Ending balance $9,100.00 $9,100.00 $9,100.00",
                "Principal Interest Total",
                "11/15/2026 Scheduled Payment $900.00 $100.00 $1,000.00",
            ]
        ]
    )
    assert stmt.account_hint.account_type == "loan"
    assert stmt.opening_balance_cents == 1_000_000
    assert stmt.closing_balance_cents == 910_000
    assert sorted(r.amount_cents for r in stmt.rows) == [-100_000, 10_000]
    assert _reconciles(stmt)


def test_card_number_found_below_first_transaction() -> None:
    stmt = _one(
        [
            [
                "Chase United Explorer Card",
                "Statement Period: 08/09/2026 - 09/08/2026",
                "Previous Balance $10.00",
                "New Balance $30.00",
                "08/12 GROCERY STORE 20.00",
                "Account Number: XXXX XXXX XXXX 9687",
            ]
        ]
    )
    assert stmt.account_hint.last4 == "9687"


def test_bank_section_header_split_over_two_lines() -> None:
    result = parse_pdf(
        _build_pdf(
            [
                [
                    "Capital One",
                    "Statement Period Nov 1 - Nov 30, 2026",
                    "360 Checking - 11112222",
                    "DATE DESCRIPTION CATEGORY AMOUNT BALANCE",
                    "Nov 1 Opening Balance $500.00",
                    "Nov 5 Deposit from ACME Credit + $100.00 $600.00",
                    "Nov 30 Closing Balance $600.00",
                    "Discover - Online Account - 3333444455",
                    "ONLINE SAVINGS",
                    "DATE DESCRIPTION CATEGORY AMOUNT BALANCE",
                    "Nov 1 Opening Balance $0.00",
                    "Nov 30 Closing Balance $0.00",
                ]
            ]
        ),
        job_id="j",
        file_sha256="e" * 64,
    )
    kinds = sorted((s.account_hint.account_type, s.account_hint.last4) for s in result.statements)
    assert kinds == [("checking", "2222"), ("savings", "4455")]


def test_new_balance_with_equals_sign_is_the_closing_balance() -> None:
    stmt = _one(
        [
            [
                "Capital One Quicksilver",
                "May 10, 2026 - Jun 9, 2026",
                "Previous Balance $100.00",
                "New Balance Minimum Payment Due",
                "- $150.00 $0.00",
                "New Balance = -$50.00",
                "Transactions",
                "May 20 May 20 CAPITAL ONE AUTOPAY PYMT - $150.00",
            ]
        ]
    )
    assert stmt.closing_balance_cents == -5_000
    assert _reconciles(stmt)


def test_negative_previous_balance_written_minus_space_dollar() -> None:
    stmt = _one(
        [
            [
                "Capital One Quicksilver",
                "May 10, 2026 - Jun 9, 2026",
                "Previous Balance - $40.00",
                "Other Credits - $10.00",
                "New Balance = -$50.00",
                "Transactions",
                "May 20 May 20 MERCHANT REFUND - $10.00",
            ]
        ]
    )
    assert stmt.opening_balance_cents == -4_000
    assert stmt.closing_balance_cents == -5_000
    assert _reconciles(stmt)


def test_zero_activity_card_with_as_of_dated_balances_still_yields_a_statement() -> None:
    stmt = _one(
        [
            [
                "Rewards Mastercard |Account Ending1234 |Statement Period 10/09/26 - 11/08/26",
                "Previous Balance as of10/08/26 $0.00 Statement Balance: $0.00",
                "Payments $0.00 Minimum Payment Due: $0.00",
                "Statement Balance as of 11/08/26 = $0.00",
                "Statement Balance as of 11/08/26: (account ending 1234) $0.00",
            ]
        ]
    )
    assert stmt.account_hint.account_type == "credit_card"
    assert stmt.account_hint.last4 == "1234"
    assert stmt.opening_balance_cents == 0
    assert stmt.closing_balance_cents == 0
    assert stmt.rows == []


def test_loan_row_that_does_not_add_up_is_not_guessed() -> None:
    stmt = _one(
        [
            [
                "SoFi Personal Loan",
                "Statement Period: 11/01/2026 - 11/30/2026",
                "Loan Balance $9,100.00",
                "Starting Balance $10,000.00",
                "Ending balance $9,100.00",
                "Principal Interest Total",
                "11/15/2026 Scheduled Payment $300.00 $50.00 $400.00",
            ]
        ]
    )
    assert stmt.account_hint.account_type == "loan"  # type: ignore[attr-defined]
    assert stmt.rows == []  # no invented $50 row; reconciliation flags the gap
    assert not _reconciles(stmt)


def test_impossible_day_in_short_period_does_not_fail_the_file() -> None:
    result = parse_pdf(
        _build_pdf(
            [
                [
                    "Example Card Statement",
                    "Feb 1 - Feb 30, 2026",
                    "Previous Balance $0.00",
                    "New Balance $10.00",
                    "02/05/2026 CAFE $10.00",
                ]
            ]
        ),
        job_id="j",
        file_sha256="e" * 64,
    )
    assert isinstance(result, ParseResult)


def test_short_period_wraps_the_year() -> None:
    stmt = _one(
        [
            [
                "Example Card Statement",
                "Dec 15 - Jan 14, 2027",
                "Previous Balance $0.00",
                "New Balance $10.00",
                "12/20 CAFE $10.00",
            ]
        ]
    )
    assert stmt.period_start == date(2026, 12, 15)  # type: ignore[attr-defined]
    assert stmt.period_end == date(2027, 1, 14)  # type: ignore[attr-defined]
