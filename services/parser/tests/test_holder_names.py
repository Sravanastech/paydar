"""Statement-holder name extraction (Wave 1.2): PDF headers yield names, OFX/CSV yield none."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path

from paydar_contracts.parse import ParseResult
from paydar_parser.pdf_parser import parse_pdf
from paydar_parser.worker import parse_file
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SYNTHETIC_DIR = _REPO_ROOT / "fixtures" / "synthetic"


def _build_pdf(lines: list[str]) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    y = 750
    c.setFont("Helvetica", 10)
    for line in lines:
        c.drawString(50, y, line)
        y -= 16
    c.showPage()
    c.save()
    return buf.getvalue()


def test_chase_pdf_extracts_holder_name() -> None:
    pdf = _build_pdf(
        [
            "Chase Freedom Unlimited Credit Card",
            "JANE Q SAMPLE",
            "123 MAIN ST APT 4",
            "SPRINGFIELD IL 62701",
            "Card Ending in 9012",
            "Opening/Closing Date 07/01/26 - 07/31/26",
            "Previous Balance: $100.00",
            "New Balance: $150.00",
            "Purchases",
            "07/03 TRADER JOES #104 SAN FRANCISCO $50.00",
            "Page 1 of 1",
        ]
    )
    sha = hashlib.sha256(pdf).hexdigest()
    result = parse_pdf(pdf, job_id="holder-chase", file_sha256=sha)
    assert len(result.statements) == 1
    stmt = result.statements[0]
    assert stmt.account_hint.institution_key == "chase"
    assert stmt.holder_names_hint == ("JANE Q SAMPLE",)
    # The name block must not leak into transaction rows.
    assert all("SAMPLE" not in r.raw_description for r in stmt.rows)


def test_capone_multi_account_extracts_holder_name() -> None:
    pdf = _build_pdf(
        [
            "Capital One 360 Statement",
            "JANE Q SAMPLE",
            "JOHN R SAMPLE JR",
            "456 OAK AVENUE",
            "RICHMOND VA 23060",
            "Statement Period: 07/01/2026 - 07/31/2026",
            "360 Checking - 1234",
            "Opening Balance $1,000.00",
            "07/05/2026 ACME CORP PAYROLL $500.00",
            "Closing Balance $1,500.00",
            "360 Performance Savings - 5678",
            "Opening Balance $2,000.00",
            "07/31/2026 MONTHLY INTEREST PAID $2.00",
            "Closing Balance $2,002.00",
        ]
    )
    sha = hashlib.sha256(pdf).hexdigest()
    result = parse_pdf(pdf, job_id="holder-capone", file_sha256=sha)
    assert len(result.statements) == 2
    for stmt in result.statements:
        assert stmt.account_hint.institution_key == "capital_one"
        assert stmt.holder_names_hint == ("JANE Q SAMPLE", "JOHN R SAMPLE JR")


def test_ofx_without_name_returns_empty_hint() -> None:
    ofx_path = _SYNTHETIC_DIR / "synthbank" / "checking" / "2026-07.ofx"
    result = parse_file(ofx_path, job_id="holder-ofx")
    assert isinstance(result, ParseResult)
    assert result.statements
    assert all(stmt.holder_names_hint == () for stmt in result.statements)

    csv_path = _SYNTHETIC_DIR / "synthbank" / "checking" / "2026-07.csv"
    csv_result = parse_file(csv_path, job_id="holder-csv")
    assert isinstance(csv_result, ParseResult)
    assert all(stmt.holder_names_hint == () for stmt in csv_result.statements)


def test_pdf_without_address_block_has_no_holder_hint() -> None:
    pdf = _build_pdf(
        [
            "Chase Total Checking",
            "Account Number: XXXX-4821",
            "Statement Period: 07/01/2026 - 07/31/2026",
            "Opening Balance: $1,500.00",
            "Closing Balance: $1,450.00",
            "07/03/2026 METRO APARTMENTS RENT -$50.00",
        ]
    )
    result = parse_pdf(pdf, job_id="holder-none", file_sha256=hashlib.sha256(pdf).hexdigest())
    assert result.statements[0].holder_names_hint == ()
