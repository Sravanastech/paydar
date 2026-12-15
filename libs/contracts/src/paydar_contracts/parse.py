"""Pydantic contracts for parsed statements, spool jobs, and ingestion outcomes."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

AccountClass = Literal["asset", "liability"]
AccountType = Literal[
    "checking",
    "savings",
    "cash",
    "brokerage_cash",
    "brokerage",
    "retirement",
    "credit_card",
    "loan",
    "mortgage",
]
AccountTypeSource = Literal["detected", "default"]
Direction = Literal["inflow", "outflow", "contra_expense", "transfer", "adjustment"]
TxStatus = Literal["pending", "posted"]
TransferStatus = Literal["matched", "unmatched", "n_a"]
ReconStatus = Literal["pending", "reconciled", "mismatch", "accepted_with_delta"]
KindHint = Literal[
    "purchase",
    "payment",
    "refund",
    "fee",
    "interest",
    "principal",
    "capitalised_interest",
    "other",
]
FileFormat = Literal["ofx", "qfx", "csv", "pdf", "pdf_ocr"]
BalanceSource = Literal["statement", "running_balance", "none"]
Lifecycle = Literal["detected", "parsed", "imported", "archived", "deleted", "needs_attention"]
AttentionReason = Literal["needs_password", "unknown_institution", "recon_mismatch", "parse_failed"]
IngestStatus = Literal[
    "pending",
    "imported",
    "awaiting_account",
    "holder_review",
    "parse_failed",
    "rejected_limits",
    "no_parser",
    "needs_password",
]
InboxMode = Literal["absorb", "retain"]
ReviewReason = Literal[
    "low_confidence",
    "ocr",
    "unmatched_transfer",
    "possible_duplicate",
    "estimated_split",
    "suspicious_text",
    "new_account",
    "uncategorized",
]
ParseErrorCode = Literal[
    "hash_mismatch",
    "path_escape",
    "symlink_refused",
    "not_found",
    "oversize",
    "unsupported_type",
    "no_parser",
    "needs_password",
    "parse_failed",
    "rejected_limits",
    "internal_error",
]


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AccountHint(_FrozenModel):
    institution_key: str
    account_type: AccountType
    last4: str | None = Field(default=None, pattern=r"^\d{4}$")
    # "default": the statement never said what kind of account it is and the parser fell
    # back to a guess. The importer must not auto-create an account from a guessed type.
    type_source: AccountTypeSource = "detected"


class ParsedRow(_FrozenModel):
    post_date: date
    tx_date: date | None = None
    amount_cents: int
    raw_description: str = Field(min_length=1, max_length=500)
    fitid: str | None = None
    status: TxStatus = "posted"
    orig_amount_minor: int | None = None
    orig_currency: str | None = None
    kind_hint: KindHint = "other"
    row_confidence: float = 1.0
    source_page: int | None = None


SecurityType = Literal["stock", "fund", "bond", "option", "crypto", "cash", "other"]
INVESTMENT_ACCOUNT_TYPES: frozenset[str] = frozenset({"brokerage", "retirement"})


class ParsedHolding(_FrozenModel):
    """One position (or the cash line) of an investment account on the statement date.

    Quantities and prices are exact decimal strings; money is integer cents.
    """

    symbol: str | None = Field(default=None, max_length=32)
    description: str = Field(min_length=1, max_length=200)
    security_type: SecurityType = "other"
    quantity: str = Field(pattern=r"^-?\d+(\.\d+)?$", max_length=40)
    unit_price: str | None = Field(default=None, pattern=r"^-?\d+(\.\d+)?$", max_length=40)
    market_value_cents: int
    cost_basis_cents: int | None = None


class ParsedStatement(_FrozenModel):
    account_hint: AccountHint
    period_start: date
    period_end: date
    opening_balance_cents: int | None = None
    closing_balance_cents: int | None = None
    balance_source: BalanceSource = "none"
    summary: dict[str, int] | None = None
    rows: list[ParsedRow]
    # Holder name(s) as printed on the statement header; PII, vault-only. Empty for OFX/CSV.
    holder_names_hint: tuple[str, ...] = ()
    # Investment accounts only: every position plus one "cash" line, as of period_end.
    # Their sum is the account's value; rows hold cash events only (income, transfers, fees).
    holdings: list[ParsedHolding] = Field(default_factory=list)


class ParseResult(_FrozenModel):
    job_id: str
    file_sha256: str
    parser_id: str
    file_format: FileFormat
    statements: list[ParsedStatement]
    warnings: list[str] = Field(default_factory=list)


class ParseError(_FrozenModel):
    job_id: str
    error_code: ParseErrorCode


class FileMeta(_FrozenModel):
    file_sha256: str
    source_name_hint: str
    size_bytes: int
    file_mtime: datetime
    detected_at: datetime


class ImportOutcome(_FrozenModel):
    file_sha256: str
    status: IngestStatus
    statement_ids: list[str]
    rows_parsed: int
    rows_inserted: int
    rows_duplicate: int
    recon_statuses: list[ReconStatus]
    error_code: str | None = None


class UnlockReport(_FrozenModel):
    failures_before: int
    migrations_applied: list[int]
    chain_ok: bool
    integrity_ok: bool
