"""Redacted layout of a PDF statement, safe for the owner to share while a parser is written.

Only words from a fixed list of statement vocabulary survive. Every digit becomes 9, every
other word becomes ``x``, grouped amounts all read 9,999 (or ``X`` when it looks like a ticker), and e-mail addresses or links
become ``x``. Names, addresses, account numbers, amounts and holdings never come out.
"""

from __future__ import annotations

import io
import logging
import re

import pdfplumber

from paydar_parser.pdf_parser import MAX_PAGES, PdfTooManyPages

logging.getLogger("pdfminer").setLevel(logging.WARNING)

MAX_LINES = 2000

# Statement vocabulary. No first names, surnames, cities or streets: words that are also
# common names (bill, mark, grant, rich, hope, will) are left out on purpose.
_WORDS = frozenset(
    """
    a an and as at by for from in into of on or per the to with without your you our we us
    is are be been not no yes all any each other this that these those than then if only
    account accounts accountholder owner owners joint individual custodial trust tod
    statement statements summary detail details period ending beginning opening closing
    begin end start date dates trade settle settlement settled pending posted as-of
    value values total totals subtotal net gross change changes market price prices
    quantity qty shares share units unit cost basis unrealized realized gain gains loss losses
    gain/loss short long term short-term long-term holding holdings position positions
    portfolio asset assets allocation class classes type types category description
    symbol cusip ticker security securities stock stocks equity equities etf etfs fund funds
    mutual index bond bonds note notes treasury municipal corporate cd cds option options
    call put calls puts contract contracts expiration strike crypto cryptocurrency coin coins
    cash core money sweep deposit deposits withdrawal withdrawals transfer transfers transferred
    contribution contributions distribution distributions rollover conversion conversions
    employer employee match matching vested vesting loan loans plan plans source sources
    pre-tax roth after-tax traditional rollover ira iras sep simple 401k 403b 457 hsa brokerage
    retirement taxable non-retirement margin buying power available balance balances
    activity activities transaction transactions history bought sold buy sell purchase
    purchased purchases sale sales sell-short reinvest reinvested reinvestment reinvestments
    dividend dividends interest income capital distribution qualified ordinary nonqualified
    return returns of fee fees commission commissions charge charges expense expenses tax taxes
    withheld withholding foreign federal state adjustment adjustments journal journaled
    credit credits debit debits received paid payment payments receipt receipts
    estimated annual yield rate rates ytd year-to-date this-period year month quarter
    page pages continued see notes important information disclosure disclosures
    fidelity robinhood investments securities llc inc corp co brokerage services financial
    netbenefits workplace benefits rewards gold
    beginning-value ending-value change-in-value additions subtractions
    jan feb mar apr may jun jul aug sep sept oct nov dec january february march april june
    july august september october november december
    usd percent pct na n/a none investment report reports number card ending
    """.split()
)

_DIGIT = re.compile(r"\d")
# Any comma-grouped number shows as 9,999 so the size of an amount never shows.
_GROUPED = re.compile(r"\d{1,3}(?:,\d{3})+")
_LETTERS = re.compile(r"[A-Za-z]+")
_CONTACT = re.compile(r"@|https?:|www\.", re.IGNORECASE)
_WIDE_GAP = re.compile(r" {3,}")
_TICKER_MAX = 5


def _word(token: str) -> str:
    """Keep a listed word, hide any other run of letters."""
    if token.lower() in _WORDS:
        return token
    if token.isupper() and len(token) <= _TICKER_MAX:
        return "X"
    return "x"


def redact_token(token: str) -> str:
    """One space-free token: listed words kept, digits to 9, other letters hidden."""
    if _CONTACT.search(token):
        return "x"
    bare = token.strip(".,:;()[]$%*\"'")
    if bare and bare.lower() in _WORDS:
        return token
    return _LETTERS.sub(lambda m: _word(m.group()), _DIGIT.sub("9", _GROUPED.sub("9,999", token)))


def redact_line(line: str) -> str:
    """A line with column gaps shown as `|` and every token redacted."""
    cells = _WIDE_GAP.split(line.strip())
    return " | ".join(" ".join(redact_token(t) for t in cell.split()) for cell in cells)


def shape_pages(pages: list[str]) -> list[str]:
    """Redacted lines per page, runs of identically shaped lines folded into one."""
    out: list[str] = []
    for number, text in enumerate(pages, start=1):
        out.append(f"--- page {number} ---")
        last, repeats = None, 0
        for raw in text.splitlines():
            line = redact_line(raw)
            if not line:
                continue
            if line == last:
                repeats += 1
                continue
            if repeats:
                out[-1] += f"   [x{repeats + 1}]"
            out.append(line)
            last, repeats = line, 0
        if repeats:
            out[-1] += f"   [x{repeats + 1}]"
    if len(out) > MAX_LINES:
        out = [*out[:MAX_LINES], f"... {len(out) - MAX_LINES} more lines cut"]
    return out


def pdf_shape(data: bytes) -> list[str]:
    """Redacted layout of every page of a PDF."""
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        if len(pdf.pages) > MAX_PAGES:
            msg = f"PDF has more than {MAX_PAGES} pages"
            raise PdfTooManyPages(msg)
        pages = [page.extract_text(layout=True) or "" for page in pdf.pages]
    return shape_pages(pages)
