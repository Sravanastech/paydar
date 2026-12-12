"""PDF statement parser using pdfplumber with exact integer-cent arithmetic."""

from __future__ import annotations

import io
import logging
import re
from dataclasses import dataclass
from datetime import date
from typing import Literal

import pdfplumber
from paydar_contracts.parse import (
    AccountHint,
    AccountType,
    BalanceSource,
    KindHint,
    ParsedRow,
    ParsedStatement,
    ParseResult,
)
from pdfminer.pdfdocument import PDFPasswordIncorrect
from pdfplumber.utils.exceptions import PdfminerException

from paydar_parser.ofx import parse_amount_cents

# pdfminer DEBUG logs echo raw page tokens (names, addresses, amounts): never let them through.
logging.getLogger("pdfminer").setLevel(logging.WARNING)

_MAX_DESC_LEN = 500
_TWO_DIGIT_YEAR_BASE = 2000
_TWO_DIGIT_YEAR_LEN = 2

_SectionKind = Literal["credits", "debits", "fees", "interest", "other"]


class PdfPasswordRequired(Exception):
    """Raised when an encrypted PDF is opened without a password."""


class PdfPasswordInvalid(Exception):
    """Raised when an encrypted PDF cannot be decrypted with the supplied password."""


class PdfNoStatementError(ValueError):
    """Raised when an unencrypted PDF contains no extractable statement data."""


_INSTITUTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("synthbank", re.compile(r"\bsynthbank\b", re.IGNORECASE)),
    ("synthcard", re.compile(r"\bsynthcard\b", re.IGNORECASE)),
    ("chase", re.compile(r"\b(?:jpmorgan\s+)?chase\b", re.IGNORECASE)),
    ("amex", re.compile(r"\b(?:american\s+express|amex)\b", re.IGNORECASE)),
    ("bofa", re.compile(r"\b(?:bank\s+of\s+america|bofa)\b", re.IGNORECASE)),
    ("citi", re.compile(r"\b(?:citibank|citi\s*cards?|citi)\b", re.IGNORECASE)),
    ("capital_one", re.compile(r"\bcapital\s+one\b", re.IGNORECASE)),
    ("wells_fargo", re.compile(r"\bwells\s+fargo\b", re.IGNORECASE)),
    ("discover", re.compile(r"\bdiscover\b", re.IGNORECASE)),
    ("fidelity", re.compile(r"\bfidelity\b", re.IGNORECASE)),
)

_CREDIT_CARD_RE = re.compile(
    r"\b(?:credit\s+card|previous\s+balance|new\s+balance|minimum\s+payment"
    r"|statement\s+closing\s+date|card\s+ending|credit\s+limit|ultimate\s+rewards|synthcard)\b",
    re.IGNORECASE,
)
_LOAN_RE = re.compile(
    r"\b(?:auto\s+loan|car\s+loan|vehicle\s+loan|installment\s+loan|principal\s+balance"
    r"|unpaid\s+principal|loan\s+balance|loan\s+number|payment\s+detail)\b",
    re.IGNORECASE,
)
_SAVINGS_RE = re.compile(r"\bsavings\b", re.IGNORECASE)
_CHECKING_RE = re.compile(r"\bchecking\b", re.IGNORECASE)

_LAST4_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:card|account|acct\.?)\s+ending\s+(?:in\s+)?[:#-]?\s*(\d{4})\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bending\s+in\s*[:#-]?\s*(\d{4})\b", re.IGNORECASE),
    re.compile(
        r"(?:account|card)\s*(?:number|no\.?|#)\s*[:#-]?\s*(?:[X*•.\-\s]*?)(\d{4})\b",
        re.IGNORECASE,
    ),
    re.compile(r"(?:[X*•]{4}[-\s]?)+(\d{4})\b", re.IGNORECASE),
    re.compile(r"\b(?:checking|savings)\s*(?:-|\.\.\.)\s*\d*?(\d{4})\b", re.IGNORECASE),
)

_MONTH_NAMES = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?"
    r"|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
_MONTH_MAP: dict[str, int] = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}

_DATE_PATTERN = rf"(?:\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}/\d{{1,2}}/\d{{2,4}}|{_MONTH_NAMES}\s+\d{{1,2}},?\s+\d{{4}})"
_PERIOD_RE = re.compile(
    rf"(?:statement\s+period|opening/closing\s+date|billing\s+period|period)"
    rf"\s*[:#-]?\s*({_DATE_PATTERN})\s*(?:-|\u2013|\u2014|to|through)\s*({_DATE_PATTERN})",
    re.IGNORECASE,
)
_BARE_PERIOD_RE = re.compile(
    rf"^\s*({_DATE_PATTERN})\s*(?:-|\u2013|\u2014|to|through)\s*({_DATE_PATTERN})\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_CLOSING_DATE_RE = re.compile(
    rf"(?:statement\s+)?closing\s+date\s*[:#-]?\s*({_DATE_PATTERN})",
    re.IGNORECASE,
)

_AMOUNT_BODY = (
    r"(?:"
    r"\(\s*\$?\d{1,3}(?:,\d{3})*\.\d{2}\s*\)"
    r"|[+\-]?\s*\$\s*[+\-]?\d{1,3}(?:,\d{3})*\.\d{2}(?:\s*(?:CR|DR))?"
    r"|[+\-]?\d{1,3}(?:,\d{3})*\.\d{2}(?:-|\s*(?:CR|DR))?"
    r")"
)
_OPENING_BAL_RE = re.compile(
    rf"\b(?:opening|beginning|previous)\s+balance\b\s*[:#-]?\s*({_AMOUNT_BODY})",
    re.IGNORECASE,
)
_CLOSING_BAL_RE = re.compile(
    rf"\b(?:closing|ending|new|principal|unpaid\s+principal|current|loan)\s+balance\b\s*[:#-]?\s*({_AMOUNT_BODY})",
    re.IGNORECASE,
)

_ROW_DATE_PATTERN = (
    rf"(?:\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}/\d{{1,2}}(?:/\d{{2,4}})?|{_MONTH_NAMES}\s+\d{{1,2}})"
)
_TX_ROW_TWO_AMOUNTS_RE = re.compile(
    rf"^\s*({_ROW_DATE_PATTERN})(?:\s+({_ROW_DATE_PATTERN}))?\s+(.+?)\s+"
    rf"({_AMOUNT_BODY})\s+({_AMOUNT_BODY})\s*$",
    re.IGNORECASE,
)
_TX_ROW_ONE_AMOUNT_RE = re.compile(
    rf"^\s*({_ROW_DATE_PATTERN})(?:\s+({_ROW_DATE_PATTERN}))?\s+(.+?)(?:\s+|(?<=[A-Za-z]))"
    rf"({_AMOUNT_BODY})\s*$",
    re.IGNORECASE,
)
_TRAILING_AMOUNT_RE = re.compile(rf"({_AMOUNT_BODY})\s*$", re.IGNORECASE)
_LEADING_DATE_RE = re.compile(rf"^\s*{_ROW_DATE_PATTERN}\b", re.IGNORECASE)
_BALANCE_LINE_RE = re.compile(
    rf"^\s*(?:{_ROW_DATE_PATTERN}\s+)?(opening|beginning|previous|closing|ending|new)\s+balance\b.*?({_AMOUNT_BODY})\s*$",
    re.IGNORECASE,
)
_ACCOUNT_SECTION_RE = re.compile(
    r"^.*?\b(checking|savings?)\s*-\s*\d*?(\d{4})\s*$",
    re.IGNORECASE,
)

_SECTION_HEADERS: tuple[tuple[_SectionKind, re.Pattern[str]], ...] = (
    (
        "credits",
        re.compile(
            r"^(?:payments?\s+(?:and|&)\s+credits?|payments?|credits?|deposits?(?:\s+(?:and|&)\s+additions?)?)$",
            re.IGNORECASE,
        ),
    ),
    (
        "debits",
        re.compile(
            r"^(?:withdrawals?(?:\s+(?:and|&)\s+debits?)?|debits?|checks?|atm\s+(?:and|&)\s+debit\s+card)$",
            re.IGNORECASE,
        ),
    ),
    (
        "fees",
        re.compile(r"^(?:fees?(?:\s+charged)?|service\s+charges?)$", re.IGNORECASE),
    ),
    (
        "interest",
        re.compile(r"^(?:interest(?:\s+charged)?|finance\s+charges?)$", re.IGNORECASE),
    ),
    (
        "other",
        re.compile(
            r"^(?:purchases?(?:\s+(?:and|&)\s+adjustments?)?|account\s+activity|transactions?|transaction\s+detail|account\s+summary)$",
            re.IGNORECASE,
        ),
    ),
)

_NON_CONTINUATION_RE = re.compile(
    r"^(?:"
    r"page\s+\d+(?:\s+of\s+\d+)?"
    r"|continued\b"
    r"|date\s+(?:post\s+date\s+)?description\b"
    r"|trans(?:action)?\s+date\b"
    r"|total\b|subtotal\b|\d{4}\s+totals?\b"
    r"|see\s*reverse"
    r"|(?:opening|beginning|previous|closing|ending|new)\s+balance\b"
    r"|minimum\s+payment\b|payment\s+due\b|credit\s+limit\b"
    r"|statement\s+(?:period|closing|summary)\b"
    r"|account\s+(?:number|summary|ending)\b"
    r"|customer\s+service\b|www\.|https?://"
    r")",
    re.IGNORECASE,
)
# Holder names sit in the mailing block right above the street (or PO box) line.
_HOLDER_INSTITUTIONS = frozenset({"chase", "capital_one"})
_MAX_HOLDER_NAMES = 4
_ADDRESS_LINE_RE = re.compile(
    r"^\s*(?:\d+[A-Z]?\s+(?:[A-Z0-9.'#-]+\s+)*?"
    r"(?:ST|STREET|AVE|AVENUE|RD|ROAD|DR|DRIVE|LN|LANE|BLVD|BOULEVARD|CT|COURT|WAY"
    r"|PL|PLACE|CIR|CIRCLE|PKWY|PARKWAY|HWY|HIGHWAY|TER|TERRACE|TRL|TRAIL|SQ|LOOP)\b.*"
    r"|P\.?\s*O\.?\s+BOX\s+\d+.*)$",
    re.IGNORECASE,
)
_HOLDER_NAME_RE = re.compile(r"^[A-Z][A-Z'.-]*(?:,?\s+[A-Z][A-Z'.-]*){1,4}$")
_HOLDER_STOPWORDS = frozenset(
    {"BANK", "CHASE", "CAPITAL", "CARD", "STATEMENT", "ACCOUNT", "CREDIT", "JPMORGAN", "BOX"}
)
_BALANCE_TABLE_HEADER_RE = re.compile(
    r"^\s*date\s+description\s+(?:category\s+)?amount\s+balance\s*$",
    re.IGNORECASE,
)


@dataclass
class _DraftRow:
    post_date: date
    tx_date: date | None
    amount_cents: int
    description_parts: list[str]
    kind_hint: KindHint
    source_page: int


def _is_password_error(exc: Exception) -> bool:
    if isinstance(exc, PDFPasswordIncorrect):
        return True
    if isinstance(exc.__cause__, PDFPasswordIncorrect):
        return True
    return any(isinstance(arg, PDFPasswordIncorrect) for arg in exc.args)


def _extract_pages_lines(
    data: bytes,
    *,
    password: str | None,
) -> list[tuple[int, list[str]]]:
    try:
        with pdfplumber.open(io.BytesIO(data), password=password or "") as pdf:
            pages_lines: list[tuple[int, list[str]]] = []
            for idx, page in enumerate(pdf.pages, start=1):
                text = page.extract_text(layout=False) or ""
                lines = [line.strip() for line in text.splitlines() if line.strip()]
                pages_lines.append((idx, lines))
            return pages_lines
    except (PdfminerException, PDFPasswordIncorrect) as exc:
        if _is_password_error(exc):
            if password is None:
                msg = "PDF requires a password"
                raise PdfPasswordRequired(msg) from exc
            msg = "Invalid PDF password"
            raise PdfPasswordInvalid(msg) from exc
        msg = f"Failed to open PDF: {exc}"
        raise ValueError(msg) from exc


def _detect_institution(header_text: str) -> str:
    for key, pattern in _INSTITUTION_PATTERNS:
        if pattern.search(header_text):
            return key
    return "pdf_generic"


def _detect_account_type(header_text: str) -> AccountType:
    if _CREDIT_CARD_RE.search(header_text):
        return "credit_card"
    if _LOAN_RE.search(header_text):
        return "loan"
    if _SAVINGS_RE.search(header_text) and not _CHECKING_RE.search(header_text):
        return "savings"
    return "checking"


def _extract_last4(header_text: str) -> str | None:
    for pattern in _LAST4_PATTERNS:
        match = pattern.search(header_text)
        if match is not None:
            return match.group(1)
    return None


def _parse_full_date(raw: str) -> date:
    cleaned = raw.strip().replace(",", "")
    if "-" in cleaned and cleaned[0].isdigit():
        year_s, month_s, day_s = cleaned.split("-")
        return date(int(year_s), int(month_s), int(day_s))
    if "/" in cleaned:
        parts = cleaned.split("/")
        month = int(parts[0])
        day = int(parts[1])
        year = int(parts[2])
        if len(parts[2]) == _TWO_DIGIT_YEAR_LEN:
            year += _TWO_DIGIT_YEAR_BASE
        return date(year, month, day)
    tokens = cleaned.split()
    month = _MONTH_MAP[tokens[0][:3].lower()]
    day = int(tokens[1])
    year = int(tokens[2])
    if len(tokens[2]) == _TWO_DIGIT_YEAR_LEN:
        year += _TWO_DIGIT_YEAR_BASE
    return date(year, month, day)


def _extract_period(full_text: str) -> tuple[date | None, date | None]:
    match = _PERIOD_RE.search(full_text)
    if match is not None:
        return _parse_full_date(match.group(1)), _parse_full_date(match.group(2))
    bare_match = _BARE_PERIOD_RE.search(full_text)
    if bare_match is not None:
        return _parse_full_date(bare_match.group(1)), _parse_full_date(bare_match.group(2))
    closing_match = _CLOSING_DATE_RE.search(full_text)
    if closing_match is not None:
        return None, _parse_full_date(closing_match.group(1))
    return None, None


def _parse_pdf_date(
    raw: str,
    *,
    period_start: date | None,
    period_end: date | None,
) -> date:
    cleaned = raw.strip().replace(",", "")
    if ("-" in cleaned and cleaned[0].isdigit()) or cleaned.count("/") == 2:  # noqa: PLR2004
        return _parse_full_date(cleaned)

    if "/" in cleaned:
        month_s, day_s = cleaned.split("/")
        month = int(month_s)
        day = int(day_s)
    else:
        tokens = cleaned.split()
        month = _MONTH_MAP[tokens[0][:3].lower()]
        day = int(tokens[1])
        if len(tokens) == 3:  # noqa: PLR2004
            return date(int(tokens[2]), month, day)

    if period_start is not None and period_end is not None:
        if period_start.year != period_end.year:
            year = period_start.year if month >= period_start.month else period_end.year
        else:
            year = period_end.year
        return date(year, month, day)

    if period_end is not None:
        year = period_end.year - 1 if month > period_end.month else period_end.year
        return date(year, month, day)

    if period_start is not None:
        year = period_start.year + 1 if month < period_start.month else period_start.year
        return date(year, month, day)

    return date(date.today().year, month, day)


def _parse_signed_pdf_amount(raw: str) -> tuple[int, bool, bool, bool]:
    """Return (abs_cents, has_negative_marker, is_cr, is_dr) without floats."""
    cleaned = raw.strip()
    is_cr = False
    is_dr = False
    negative = False

    upper = cleaned.upper()
    if upper.endswith("CR"):
        is_cr = True
        cleaned = cleaned[:-2].strip()
    elif upper.endswith("DR"):
        is_dr = True
        cleaned = cleaned[:-2].strip()

    if cleaned.endswith("-"):
        negative = True
        cleaned = cleaned[:-1].strip()

    if cleaned.startswith("(") and cleaned.endswith(")"):
        negative = True
        cleaned = cleaned[1:-1].strip()

    # Handle "$-45.20" as well as "-$45.20"
    cleaned = cleaned.replace("$", "").strip()
    if cleaned.startswith("-"):
        negative = True
        cleaned = cleaned[1:].strip()
    elif cleaned.startswith("+"):
        cleaned = cleaned[1:].strip()

    abs_cents = abs(parse_amount_cents(cleaned))
    return abs_cents, negative, is_cr, is_dr


def _normalize_balance_amount(raw: str, *, account_type: AccountType) -> int:
    abs_cents, negative, is_cr, _is_dr = _parse_signed_pdf_amount(raw)
    if account_type == "credit_card":
        return -abs_cents if (negative or is_cr) else abs_cents
    return -abs_cents if negative else abs_cents


def _normalize_tx_amount(
    raw: str,
    *,
    account_type: AccountType,
    section: _SectionKind | None,
) -> int:
    abs_cents, negative, is_cr, is_dr = _parse_signed_pdf_amount(raw)
    if account_type == "credit_card":
        is_neg = negative or is_cr or (not is_dr and section == "credits")
        return -abs_cents if is_neg else abs_cents
    if account_type in ("loan", "mortgage"):
        # Loan statement payment rows reduce principal owed (negative in liability perspective)
        return -abs_cents

    # Checking / savings: deposits/credits positive, debits/withdrawals negative
    is_neg = negative or is_dr or (not is_cr and section in ("debits", "fees"))
    return -abs_cents if is_neg else abs_cents


def _infer_kind_hint(
    description: str,
    *,
    account_type: AccountType,
    amount_cents: int,
    section: _SectionKind | None,
) -> KindHint:
    lower = description.lower()
    if section == "fees" or "fee" in lower or "service charge" in lower:
        return "fee"
    if section == "interest" or "interest" in lower or "finance charge" in lower:
        return "interest"
    if "payment" in lower or "autopay" in lower:
        return "payment"
    if "refund" in lower or "return" in lower or "credit" in lower:
        return "refund"
    if account_type == "credit_card" and amount_cents > 0:
        return "purchase"
    return "other"


def _detect_section(line: str) -> _SectionKind | None:
    for kind, pattern in _SECTION_HEADERS:
        if pattern.match(line):
            return kind
    return None


def _match_tx_line(line: str) -> tuple[str, str | None, str, str] | None:
    match_two = _TX_ROW_TWO_AMOUNTS_RE.match(line)
    if match_two is not None:
        return (
            match_two.group(1),
            match_two.group(2),
            match_two.group(3).strip(),
            match_two.group(4),
        )
    match_one = _TX_ROW_ONE_AMOUNT_RE.match(line)
    if match_one is not None:
        return (
            match_one.group(1),
            match_one.group(2),
            match_one.group(3).strip(),
            match_one.group(4),
        )
    return None


def _is_continuation_line(line: str) -> bool:
    if _LEADING_DATE_RE.match(line):
        return False
    if _TRAILING_AMOUNT_RE.search(line):
        return False
    return _NON_CONTINUATION_RE.match(line) is None


def _extract_rows(
    pages_lines: list[tuple[int, list[str]]],
    *,
    account_type: AccountType,
    period_start: date | None,
    period_end: date | None,
) -> list[ParsedRow]:
    drafts: list[_DraftRow] = []
    current_draft: _DraftRow | None = None
    section: _SectionKind | None = None
    in_balance_table = False

    for page_num, lines in pages_lines:
        for line in lines:
            if _BALANCE_TABLE_HEADER_RE.match(line):
                in_balance_table = True
                current_draft = None
                continue

            detected_section = _detect_section(line)
            if detected_section is not None:
                section = detected_section
                current_draft = None
                continue

            if _NON_CONTINUATION_RE.match(line) or _BALANCE_LINE_RE.match(line):
                current_draft = None
                continue

            if in_balance_table and _TX_ROW_TWO_AMOUNTS_RE.match(line) is None:
                if _LEADING_DATE_RE.match(line):
                    # In an AMOUNT + BALANCE table, single-amount dated lines (e.g.
                    # "Withdrawal for $X was Rejected $1,643.51" or "Interest Rate Change $1,000.00")
                    # are informational notices carrying only the running balance, not transactions.
                    current_draft = None
                    continue

            matched = _match_tx_line(line)
            if matched is not None:
                first_date_s, second_date_s, desc, amt_raw = matched
                lower_desc = desc.lower()
                if (
                    lower_desc.startswith(
                        (
                            "opening balance",
                            "closing balance",
                            "beginning balance",
                            "ending balance",
                            "interest rate change",
                            "rate change",
                        )
                    )
                    or "was rejected" in lower_desc
                ):
                    current_draft = None
                    continue
                if second_date_s is not None:
                    tx_date: date | None = _parse_pdf_date(
                        first_date_s, period_start=period_start, period_end=period_end
                    )
                    post_date = _parse_pdf_date(
                        second_date_s, period_start=period_start, period_end=period_end
                    )
                else:
                    tx_date = None
                    post_date = _parse_pdf_date(
                        first_date_s, period_start=period_start, period_end=period_end
                    )

                amount_cents = _normalize_tx_amount(
                    amt_raw,
                    account_type=account_type,
                    section=section,
                )
                kind_hint = _infer_kind_hint(
                    desc,
                    account_type=account_type,
                    amount_cents=amount_cents,
                    section=section,
                )
                current_draft = _DraftRow(
                    post_date=post_date,
                    tx_date=tx_date,
                    amount_cents=amount_cents,
                    description_parts=[desc],
                    kind_hint=kind_hint,
                    source_page=page_num,
                )
                drafts.append(current_draft)
                continue

            if current_draft is not None and _is_continuation_line(line):
                current_draft.description_parts.append(line)
                continue

            current_draft = None

    return [
        ParsedRow(
            post_date=draft.post_date,
            tx_date=draft.tx_date,
            amount_cents=draft.amount_cents,
            raw_description=" ".join(draft.description_parts)[:_MAX_DESC_LEN],
            kind_hint=draft.kind_hint,
            source_page=draft.source_page,
        )
        for draft in drafts
    ]


def _extract_header_lines(all_lines: list[str]) -> list[str]:
    header_lines: list[str] = []
    for line in all_lines[:40]:
        if _match_tx_line(line) is not None:
            break
        header_lines.append(line)
    return header_lines


def _looks_like_holder_name(line: str) -> bool:
    if _HOLDER_NAME_RE.match(line) is None:
        return False
    words = {w.strip(",.") for w in line.split()}
    return not words & _HOLDER_STOPWORDS


def _extract_holder_names(header_lines: list[str], institution_key: str) -> tuple[str, ...]:
    """Return holder name(s) printed above the first mailing-address line, top to bottom."""
    if institution_key not in _HOLDER_INSTITUTIONS:
        return ()
    for idx, line in enumerate(header_lines):
        if _ADDRESS_LINE_RE.match(line) is None:
            continue
        names: list[str] = []
        for prev in reversed(header_lines[max(0, idx - _MAX_HOLDER_NAMES) : idx]):
            cleaned = " ".join(prev.split())
            if not _looks_like_holder_name(cleaned):
                break
            names.append(cleaned)
        if names:
            return tuple(reversed(names))
    return ()


def _split_multi_account_sections(
    pages_lines: list[tuple[int, list[str]]],
) -> list[tuple[AccountType, str, list[tuple[int, list[str]]]]]:
    """Split multi-account bank PDFs (e.g., Capital One 360 Checking + Savings) by account header."""
    sections: list[tuple[AccountType, str, list[tuple[int, list[str]]]]] = []
    cur_type: AccountType | None = None
    cur_last4: str | None = None
    cur_pages: list[tuple[int, list[str]]] = []

    for page_num, lines in pages_lines:
        buf: list[str] = []
        for line in lines:
            sec_match = _ACCOUNT_SECTION_RE.match(line)
            if sec_match is not None:
                acct_word = sec_match.group(1).lower()
                new_type: AccountType = "savings" if acct_word.startswith("saving") else "checking"
                new_last4 = sec_match.group(2)
                if cur_type is not None and (new_type != cur_type or new_last4 != cur_last4):
                    if buf:
                        cur_pages.append((page_num, buf))
                        buf = []
                    sections.append((cur_type, cur_last4 or "", cur_pages))
                    cur_pages = []
                elif cur_type is None:
                    buf = []
                cur_type = new_type
                cur_last4 = new_last4
            buf.append(line)
        if cur_type is not None and buf:
            cur_pages.append((page_num, buf))

    if cur_type is not None and cur_pages:
        sections.append((cur_type, cur_last4 or "", cur_pages))
    return sections


def _build_statement_from_pages(  # noqa: PLR0913
    pages_lines: list[tuple[int, list[str]]],
    *,
    institution_key: str,
    account_type: AccountType,
    last4: str | None,
    period_start: date | None,
    period_end: date | None,
    holder_names: tuple[str, ...] = (),
) -> ParsedStatement | None:
    sec_lines = [line for _, lines in pages_lines for line in lines]
    sec_text = "\n".join(sec_lines)

    opening_match = _OPENING_BAL_RE.search(sec_text)
    opening_balance_cents = (
        _normalize_balance_amount(opening_match.group(1), account_type=account_type)
        if opening_match is not None
        else None
    )

    closing_match = _CLOSING_BAL_RE.search(sec_text)
    closing_balance_cents = (
        _normalize_balance_amount(closing_match.group(1), account_type=account_type)
        if closing_match is not None
        else None
    )

    rows = _extract_rows(
        pages_lines,
        account_type=account_type,
        period_start=period_start,
        period_end=period_end,
    )

    if not rows and opening_balance_cents is None and closing_balance_cents is None:
        return None

    stmt_start = period_start
    stmt_end = period_end
    if stmt_start is None:
        if rows:
            stmt_start = min(r.post_date for r in rows)
        elif stmt_end is not None:
            stmt_start = stmt_end
        else:
            return None

    if stmt_end is None:
        stmt_end = max(r.post_date for r in rows) if rows else stmt_start

    balance_source: BalanceSource = (
        "statement"
        if opening_balance_cents is not None or closing_balance_cents is not None
        else "none"
    )

    return ParsedStatement(
        account_hint=AccountHint(
            institution_key=institution_key,
            account_type=account_type,
            last4=last4,
        ),
        period_start=stmt_start,
        period_end=stmt_end,
        opening_balance_cents=opening_balance_cents,
        closing_balance_cents=closing_balance_cents,
        balance_source=balance_source,
        rows=rows,
        holder_names_hint=holder_names,
    )


def parse_pdf(
    data: bytes,
    *,
    job_id: str,
    file_sha256: str,
    password: str | None = None,
) -> ParseResult:
    """Parse a text-based PDF bank or credit card statement into a ParseResult."""
    pages_lines = _extract_pages_lines(data, password=password)
    all_lines = [line for _, lines in pages_lines for line in lines]
    if not all_lines:
        msg = "PDF contains no extractable text"
        raise PdfNoStatementError(msg)

    full_text = "\n".join(all_lines)
    header_lines = _extract_header_lines(all_lines)
    header_text = "\n".join(header_lines)

    institution_key = _detect_institution(header_text)
    if institution_key == "pdf_generic":
        page1_text = "\n".join(pages_lines[0][1]) if pages_lines else ""
        institution_key = _detect_institution(page1_text)
    period_start, period_end = _extract_period(full_text)
    holder_names = _extract_holder_names(header_lines, institution_key)

    multi_sections = _split_multi_account_sections(pages_lines)
    statements: list[ParsedStatement] = []
    if multi_sections:
        for sec_type, sec_last4, sec_pages in multi_sections:
            built = _build_statement_from_pages(
                sec_pages,
                institution_key=institution_key,
                account_type=sec_type,
                last4=sec_last4 or None,
                period_start=period_start,
                period_end=period_end,
                holder_names=holder_names,
            )
            if built is not None:
                statements.append(built)
    else:
        account_type = _detect_account_type(header_text)
        last4 = _extract_last4(header_text)
        built = _build_statement_from_pages(
            pages_lines,
            institution_key=institution_key,
            account_type=account_type,
            last4=last4,
            period_start=period_start,
            period_end=period_end,
            holder_names=holder_names,
        )
        if built is not None:
            statements.append(built)

    if not statements:
        msg = "No statement transactions or balances found in PDF"
        raise PdfNoStatementError(msg)

    return ParseResult(
        job_id=job_id,
        file_sha256=file_sha256,
        parser_id="pdf_v1",
        file_format="pdf",
        statements=statements,
    )
