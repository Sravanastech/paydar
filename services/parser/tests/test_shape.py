"""The redacted PDF shape must keep the layout and never let a name, number or holding out."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from paydar_parser.shape import redact_line, redact_token, shape_pages
from paydar_parser.worker import ShapeError, shape_file
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

_SECRETS = (
    "Priya",
    "Ramanathan",
    "PRIYA",
    "Elm",
    "Austin",
    "78701",
    "Z12345678",
    "4821",
    "AAPL",
    "NVDA",
    "Contrafund",
    "priya@example.com",
    "12,345.67",
    "1,234",
    "187.42",
)


def _statement() -> bytes:
    rows = [
        (50, "Fidelity Investments    INVESTMENT REPORT"),
        (50, "PRIYA RAMANATHAN"),
        (50, "1200 Elm Street, Austin TX 78701"),
        (50, "Account Number Z12345678   Individual - TOD   priya@example.com"),
        (50, "Account Summary   Beginning Account Value   $12,345.67"),
        (50, "Holdings"),
        (50, "Description          Symbol   Quantity   Price   Ending Value   Cost Basis"),
        (50, "APPLE INC            AAPL     10.000     187.42  1,874.20       1,234.00"),
        (50, "NVIDIA CORP          NVDA     20.000     187.42  3,748.40       2,468.00"),
        (50, "FIDELITY CONTRAFUND  FCNTX    12.500     19.99   249.88         200.00"),
        (50, "Activity   Dividends Received   AAPL   $4.82   card ending 4821"),
    ]
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.setFont("Courier", 9)
    y = 750
    for x, text in rows:
        c.drawString(x, y, text)
        y -= 14
    c.showPage()
    c.save()
    return buf.getvalue()


def test_shape_keeps_layout_words_and_hides_every_secret(tmp_path: Path) -> None:
    pdf = tmp_path / "fidelity.pdf"
    pdf.write_bytes(_statement())
    text = "\n".join(shape_file(pdf))
    for secret in _SECRETS:
        assert secret not in text, secret
    for kept in ("Holdings", "Symbol", "Quantity", "Price", "Cost Basis", "Dividends", "Fidelity"):
        assert kept in text, kept
    assert "999.99" in text  # amounts keep their shape, not their value


@pytest.mark.parametrize(
    ("token", "shown"),
    [
        ("$1,874.20", "$9,999.99"),
        ("($1,234,567.89)", "($9,999.99)"),
        ("AAPL", "X"),
        ("Ramanathan,", "x,"),
        ("RAMANATHAN", "x"),
        ("Z12345678", "X99999999"),
        ("401(k)", "999(x)"),
        ("https://fidelity.com", "x"),
        ("Total", "Total"),
        ("(Dividends)", "(Dividends)"),
    ],
)
def test_redact_token(token: str, shown: str) -> None:
    assert redact_token(token) == shown


def test_columns_and_repeated_rows_fold() -> None:
    pages = ["Symbol     Quantity\nAAPL   10\nNVDA   20\nMSFT   30\nTotal  60"]
    assert shape_pages(pages) == [
        "--- page 1 ---",
        "Symbol | Quantity",
        "X | 99   [x3]",
        "Total 99",
    ]
    assert redact_line("  Bill   Mark  ") == "x | x"  # names that are also words stay hidden


def test_shape_refuses_non_pdf(tmp_path: Path) -> None:
    other = tmp_path / "notes.csv"
    other.write_text("Date,Amount\n2026-07-01,5.00\n")
    with pytest.raises(ShapeError, match="not_pdf"):
        shape_file(other)
