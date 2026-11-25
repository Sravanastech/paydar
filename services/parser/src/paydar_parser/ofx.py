"""Pure-Python OFX/QFX (SGML 1.x and XML 2.x) statement parser."""

from __future__ import annotations

import html
import re
from datetime import date

from paydar_contracts.parse import (
    AccountHint,
    AccountType,
    BalanceSource,
    FileFormat,
    KindHint,
    ParsedRow,
    ParsedStatement,
    ParseResult,
)

_CENTS_DIGITS = 2
_DATE_PREFIX_LEN = 8
_LAST4_LEN = 4
_MAX_DESC_LEN = 500
_AMOUNT_RE = re.compile(r"^(\d*)(?:\.(\d+))?$")
_STMTRS_RE = re.compile(r"<STMTRS\b[^>]*>(.*?)</STMTRS>", re.IGNORECASE | re.DOTALL)
_CCSTMTRS_RE = re.compile(r"<CCSTMTRS\b[^>]*>(.*?)</CCSTMTRS>", re.IGNORECASE | re.DOTALL)
_STMTTRN_RE = re.compile(r"<STMTTRN\b[^>]*>(.*?)</STMTTRN>", re.IGNORECASE | re.DOTALL)
_LEDGERBAL_RE = re.compile(r"<LEDGERBAL\b[^>]*>(.*?)</LEDGERBAL>", re.IGNORECASE | re.DOTALL)
_FI_RE = re.compile(r"<FI\b[^>]*>(.*?)</FI>", re.IGNORECASE | re.DOTALL)
_BANKACCTFROM_RE = re.compile(
    r"<BANKACCTFROM\b[^>]*>(.*?)</BANKACCTFROM>", re.IGNORECASE | re.DOTALL
)
_CCACCTFROM_RE = re.compile(r"<CCACCTFROM\b[^>]*>(.*?)</CCACCTFROM>", re.IGNORECASE | re.DOTALL)
_BANKTRANLIST_RE = re.compile(
    r"<BANKTRANLIST\b[^>]*>(.*?)</BANKTRANLIST>", re.IGNORECASE | re.DOTALL
)

_ACCTTYPE_MAP: dict[str, AccountType] = {
    "CHECKING": "checking",
    "SAVINGS": "savings",
    "MONEYMRKT": "savings",
    "CREDITLINE": "loan",
}

_TRNTYPE_KIND_MAP: dict[str, KindHint] = {
    "FEE": "fee",
    "SRVCHG": "fee",
    "INT": "interest",
    "PAYMENT": "payment",
}


def parse_amount_cents(raw: str) -> int:
    """Parse a decimal money string to exact integer cents without floats."""
    cleaned = raw.strip()
    if not cleaned:
        msg = "Empty amount string"
        raise ValueError(msg)

    negative = False
    if cleaned.startswith("(") and cleaned.endswith(")"):
        negative = True
        cleaned = cleaned[1:-1].strip()

    cleaned = cleaned.replace(",", "")
    for sym in ("$", "€", "£", "¥"):
        cleaned = cleaned.replace(sym, "")
    cleaned = cleaned.strip()

    if cleaned.startswith("-"):
        negative = not negative
        cleaned = cleaned[1:].strip()
    elif cleaned.startswith("+"):
        cleaned = cleaned[1:].strip()

    match = _AMOUNT_RE.match(cleaned)
    if match is None or (not match.group(1) and not match.group(2)):
        msg = f"Invalid monetary amount: {raw!r}"
        raise ValueError(msg)

    whole_str = match.group(1) or "0"
    frac_str = match.group(2) or ""

    if len(frac_str) == 0:
        cents_part = 0
    elif len(frac_str) == 1:
        cents_part = int(frac_str) * 10
    elif len(frac_str) == _CENTS_DIGITS:
        cents_part = int(frac_str)
    else:
        extra = frac_str[_CENTS_DIGITS:]
        if any(ch != "0" for ch in extra):
            msg = f"Sub-cent precision not supported: {raw!r}"
            raise ValueError(msg)
        cents_part = int(frac_str[:_CENTS_DIGITS])

    total = int(whole_str) * 100 + cents_part
    return -total if negative else total


def _extract_tag(block: str, tag: str) -> str | None:
    match = re.search(rf"<{tag}\b[^>]*>([^<]*)", block, re.IGNORECASE)
    if match is None:
        return None
    value = html.unescape(match.group(1)).strip()
    return value if value else None


def _parse_ofx_date(raw: str) -> date:
    digits = re.match(r"^\s*(\d{8})", raw)
    if digits is None:
        msg = f"Invalid OFX date: {raw!r}"
        raise ValueError(msg)
    s = digits.group(1)
    return date(int(s[0:4]), int(s[4:6]), int(s[6:_DATE_PREFIX_LEN]))


def _extract_last4(acctid: str | None) -> str | None:
    if acctid is None:
        return None
    digits = "".join(ch for ch in acctid if ch.isdigit())
    if len(digits) < _LAST4_LEN:
        return None
    return digits[-_LAST4_LEN:]


def _decode_ofx(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _extract_institution_key(text: str) -> str:
    fi_match = _FI_RE.search(text)
    scope = fi_match.group(1) if fi_match is not None else text
    org = _extract_tag(scope, "ORG")
    if org is None:
        return "ofx"
    normalized = re.sub(r"[^a-z0-9]+", "_", org.lower()).strip("_")
    return normalized or "ofx"


def _parse_row(trn_block: str, *, negate_amount: bool) -> ParsedRow:
    dt_posted_raw = _extract_tag(trn_block, "DTPOSTED")
    trnamt_raw = _extract_tag(trn_block, "TRNAMT")
    if dt_posted_raw is None or trnamt_raw is None:
        msg = "STMTTRN missing required DTPOSTED or TRNAMT"
        raise ValueError(msg)

    post_date = _parse_ofx_date(dt_posted_raw)
    dt_user_raw = _extract_tag(trn_block, "DTUSER")
    tx_date = _parse_ofx_date(dt_user_raw) if dt_user_raw is not None else None

    amount_cents = parse_amount_cents(trnamt_raw)
    if negate_amount:
        amount_cents = -amount_cents

    name = _extract_tag(trn_block, "NAME")
    memo = _extract_tag(trn_block, "MEMO")
    trntype = (_extract_tag(trn_block, "TRNTYPE") or "").upper()

    if name and memo and memo.lower() not in name.lower():
        raw_desc = f"{name} - {memo}"
    else:
        raw_desc = name or memo or trntype or "UNKNOWN"

    fitid = _extract_tag(trn_block, "FITID")
    kind_hint: KindHint = _TRNTYPE_KIND_MAP.get(trntype, "other")

    return ParsedRow(
        post_date=post_date,
        tx_date=tx_date,
        amount_cents=amount_cents,
        raw_description=raw_desc[:_MAX_DESC_LEN],
        fitid=fitid,
        kind_hint=kind_hint,
    )


def _parse_statement_block(
    block: str,
    *,
    institution_key: str,
    is_credit_card: bool,
) -> ParsedStatement:
    if is_credit_card:
        acct_match = _CCACCTFROM_RE.search(block)
        acct_scope = acct_match.group(1) if acct_match is not None else block
        account_type: AccountType = "credit_card"
    else:
        acct_match = _BANKACCTFROM_RE.search(block)
        acct_scope = acct_match.group(1) if acct_match is not None else block
        raw_type = (_extract_tag(acct_scope, "ACCTTYPE") or "CHECKING").upper()
        account_type = _ACCTTYPE_MAP.get(raw_type, "checking")

    last4 = _extract_last4(_extract_tag(acct_scope, "ACCTID"))
    account_hint = AccountHint(
        institution_key=institution_key,
        account_type=account_type,
        last4=last4,
    )

    tranlist_match = _BANKTRANLIST_RE.search(block)
    tranlist_scope = tranlist_match.group(1) if tranlist_match is not None else block

    rows = [
        _parse_row(m.group(1), negate_amount=is_credit_card)
        for m in _STMTTRN_RE.finditer(tranlist_scope)
    ]

    dtstart_raw = _extract_tag(tranlist_scope, "DTSTART")
    dtend_raw = _extract_tag(tranlist_scope, "DTEND")
    if dtstart_raw is not None:
        period_start = _parse_ofx_date(dtstart_raw)
    elif rows:
        period_start = min(r.post_date for r in rows)
    else:
        msg = "OFX statement missing DTSTART and has no transactions"
        raise ValueError(msg)

    if dtend_raw is not None:
        period_end = _parse_ofx_date(dtend_raw)
    elif rows:
        period_end = max(r.post_date for r in rows)
    else:
        msg = "OFX statement missing DTEND and has no transactions"
        raise ValueError(msg)

    closing_balance_cents: int | None = None
    balance_source: BalanceSource = "none"
    ledger_match = _LEDGERBAL_RE.search(block)
    if ledger_match is not None:
        balamt_raw = _extract_tag(ledger_match.group(1), "BALAMT")
        if balamt_raw is not None:
            closing_balance_cents = parse_amount_cents(balamt_raw)
            if is_credit_card:
                closing_balance_cents = -closing_balance_cents
            balance_source = "statement"

    return ParsedStatement(
        account_hint=account_hint,
        period_start=period_start,
        period_end=period_end,
        opening_balance_cents=None,
        closing_balance_cents=closing_balance_cents,
        balance_source=balance_source,
        rows=rows,
    )


def parse_ofx(
    data: bytes,
    *,
    job_id: str,
    file_sha256: str,
    name_hint: str = "",
) -> ParseResult:
    """Parse an OFX/QFX statement (SGML 1.x or XML 2.x) into a ParseResult."""
    text = _decode_ofx(data)
    ofx_idx = text.upper().find("<OFX")
    if ofx_idx == -1:
        msg = "Missing <OFX> root element"
        raise ValueError(msg)

    body = text[ofx_idx:]
    institution_key = _extract_institution_key(body)

    statements: list[ParsedStatement] = []
    for match in _STMTRS_RE.finditer(body):
        statements.append(
            _parse_statement_block(
                match.group(1),
                institution_key=institution_key,
                is_credit_card=False,
            )
        )
    for match in _CCSTMTRS_RE.finditer(body):
        statements.append(
            _parse_statement_block(
                match.group(1),
                institution_key=institution_key,
                is_credit_card=True,
            )
        )

    if not statements:
        msg = "No STMTRS or CCSTMTRS statement blocks found in OFX"
        raise ValueError(msg)

    file_format: FileFormat = "qfx" if name_hint.lower().endswith(".qfx") else "ofx"
    return ParseResult(
        job_id=job_id,
        file_sha256=file_sha256,
        parser_id="ofx_v1",
        file_format=file_format,
        statements=statements,
    )
