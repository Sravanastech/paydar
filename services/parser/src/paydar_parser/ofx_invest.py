"""OFX/QFX investment statements (INVSTMTRS): positions, cash, and cash events.

Most US brokers offer a "Download for Quicken" file in this format, so one reader covers
them without any per-broker layout. Positions plus available cash make the account value.
Only cash events become rows: income paid to cash, bank transfers, fees and margin
interest. Buys, sells and reinvestments move value inside the account, so they would
distort spending and are left out on purpose.
"""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

from paydar_contracts.parse import (
    AccountHint,
    AccountType,
    KindHint,
    ParsedHolding,
    ParsedRow,
    ParsedStatement,
    SecurityType,
)

from paydar_parser.ofx import (
    _extract_last4,
    _extract_tag,
    _first_block,
    _iter_blocks,
    _parse_ofx_date,
    _parse_row,
)

_MAX_DESC_LEN = 200
_POSITION_TYPES: dict[str, SecurityType] = {
    "POSSTOCK": "stock",
    "POSMF": "fund",
    "POSDEBT": "bond",
    "POSOPT": "option",
    "POSOTHER": "other",
}
_INFO_TAGS = ("STOCKINFO", "MFINFO", "DEBTINFO", "OPTINFO", "OTHERINFO")
_INCOME_WORDS = {
    "DIV": "Dividend",
    "INTEREST": "Interest",
    "CGLONG": "Long-term capital gain",
    "CGSHORT": "Short-term capital gain",
    "MISC": "Investment income",
}
_RETIREMENT_MARKERS = ("<INV401K", "<INV401KBAL", "<INV401KSOURCE")


def _decimal(raw: str | None) -> Decimal | None:
    if raw is None:
        return None
    try:
        value = Decimal(raw.replace(",", "").strip())
    except InvalidOperation as exc:
        msg = f"Invalid number in investment statement: {raw!r}"
        raise ValueError(msg) from exc
    if not value.is_finite():
        msg = f"Invalid number in investment statement: {raw!r}"
        raise ValueError(msg)
    return value


def _plain(value: Decimal) -> str:
    """Exact decimal text without exponent or trailing zeros (``1.50`` -> ``1.5``)."""
    text = format(value.normalize(), "f")
    return "0" if text in {"-0", ""} else text


def _cents(value: Decimal) -> int:
    """Money to whole cents, rounding half to even (brokers print sub-cent market values)."""
    return int((value * 100).quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def _securities(body: str) -> dict[str, tuple[str | None, str]]:
    """CUSIP (or other unique id) to (ticker, name) from the file's SECLIST."""
    out: dict[str, tuple[str | None, str]] = {}
    seclist = _first_block(body, "SECLIST")
    if seclist is None:
        return out
    for tag in _INFO_TAGS:
        for info in _iter_blocks(seclist, tag):
            uid = _extract_tag(info, "UNIQUEID")
            if uid is None:
                continue
            ticker = _extract_tag(info, "TICKER")
            name = _extract_tag(info, "SECNAME") or ticker or "Security"
            out[uid] = ((ticker or None) and ticker[:32], name[:_MAX_DESC_LEN])
    return out


def _holdings(block: str, securities: dict[str, tuple[str | None, str]]) -> list[ParsedHolding]:
    out: list[ParsedHolding] = []
    poslist = _first_block(block, "INVPOSLIST") or ""
    for tag, security_type in _POSITION_TYPES.items():
        for pos in _iter_blocks(poslist, tag):
            uid = _extract_tag(pos, "UNIQUEID") or ""
            units = _decimal(_extract_tag(pos, "UNITS"))
            value = _decimal(_extract_tag(pos, "MKTVAL"))
            if units is None or value is None:
                msg = "investment position missing UNITS or MKTVAL"
                raise ValueError(msg)
            price = _decimal(_extract_tag(pos, "UNITPRICE"))
            if (_extract_tag(pos, "POSTYPE") or "").upper() == "SHORT" and value > 0:
                # A short position is owed, not owned: some brokers still print it positive.
                units, value = -abs(units), -value
            ticker, name = securities.get(
                uid, (None, f"Security {uid[-4:]}" if uid else "Security")
            )
            out.append(
                ParsedHolding(
                    symbol=ticker,
                    description=name,
                    security_type=security_type,
                    quantity=_plain(units),
                    unit_price=_plain(price) if price is not None else None,
                    market_value_cents=_cents(value),
                )
            )
    cash = _decimal(_extract_tag(_first_block(block, "INVBAL") or "", "AVAILCASH"))
    if cash is not None:
        out.append(
            ParsedHolding(
                description="Cash",
                security_type="cash",
                quantity=_plain(cash),
                market_value_cents=_cents(cash),
            )
        )
    return out


def _event(tran: str, *, amount: Decimal, description: str, kind: KindHint) -> ParsedRow:
    inv = _first_block(tran, "INVTRAN") or tran
    trade_raw = _extract_tag(inv, "DTTRADE")
    settle_raw = _extract_tag(inv, "DTSETTLE")
    if trade_raw is None and settle_raw is None:
        msg = "investment transaction missing DTTRADE"
        raise ValueError(msg)
    post = _parse_ofx_date(settle_raw or trade_raw or "")
    return ParsedRow(
        post_date=post,
        tx_date=_parse_ofx_date(trade_raw) if trade_raw else None,
        amount_cents=_cents(amount),
        raw_description=description[:500] or "Investment activity",
        fitid=_extract_tag(inv, "FITID"),
        kind_hint=kind,
    )


def _rows(block: str, securities: dict[str, tuple[str | None, str]]) -> list[ParsedRow]:
    tranlist = _first_block(block, "INVTRANLIST") or ""
    rows: list[ParsedRow] = []
    for tran in _iter_blocks(tranlist, "INCOME"):
        total = _decimal(_extract_tag(tran, "TOTAL")) or Decimal(0)
        word = _INCOME_WORDS.get((_extract_tag(tran, "INCOMETYPE") or "MISC").upper(), "Income")
        ticker, name = securities.get(_extract_tag(tran, "UNIQUEID") or "", (None, ""))
        rows.append(
            _event(
                tran,
                amount=total,  # a negative TOTAL is a reversal and takes money away
                description=f"{word} {ticker or name}".strip(),
                kind="interest",
            )
        )
    for tag, word in (("INVEXPENSE", "Investment fee"), ("MARGININTEREST", "Margin interest")):
        for tran in _iter_blocks(tranlist, tag):
            total = _decimal(_extract_tag(tran, "TOTAL")) or Decimal(0)
            memo = _extract_tag(tran, "MEMO")
            rows.append(_event(tran, amount=-abs(total), description=memo or word, kind="fee"))
    for tran in _iter_blocks(tranlist, "INVBANKTRAN"):
        stmttrn = _first_block(tran, "STMTTRN")
        if stmttrn is not None:
            rows.append(_parse_row(stmttrn, negate_amount=False))
    return sorted(rows, key=lambda r: (r.post_date, r.amount_cents))


def _period(block: str) -> tuple[date, date]:
    tranlist = _first_block(block, "INVTRANLIST") or ""
    asof_raw = _extract_tag(block, "DTASOF")
    end_raw = asof_raw or _extract_tag(tranlist, "DTEND")
    if end_raw is None:
        msg = "investment statement missing DTASOF and DTEND"
        raise ValueError(msg)
    end = _parse_ofx_date(end_raw)
    start_raw = _extract_tag(tranlist, "DTSTART")
    start = _parse_ofx_date(start_raw) if start_raw else end
    return min(start, end), end


def parse_investment_statements(body: str, *, institution_key: str) -> list[ParsedStatement]:
    """Every INVSTMTRS block of an OFX body, as statements with holdings."""
    securities = _securities(body)
    statements: list[ParsedStatement] = []
    for block in _iter_blocks(body, "INVSTMTRS"):
        acct = _first_block(block, "INVACCTFROM") or block
        upper = block.upper()
        account_type: AccountType = (
            "retirement" if any(m in upper for m in _RETIREMENT_MARKERS) else "brokerage"
        )
        holdings = _holdings(block, securities)
        start, end = _period(block)
        statements.append(
            ParsedStatement(
                account_hint=AccountHint(
                    institution_key=institution_key,
                    account_type=account_type,
                    last4=_extract_last4(_extract_tag(acct, "ACCTID")),
                ),
                period_start=start,
                period_end=end,
                closing_balance_cents=sum(h.market_value_cents for h in holdings)
                if holdings
                else None,
                # Summed from the positions, not printed: nothing independent to reconcile against.
                balance_source="running_balance" if holdings else "none",
                rows=_rows(block, securities),
                holdings=holdings,
            )
        )
    return statements
