"""Pure ledger domain models and StrEnums (zero float, zero I/O)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum


class AccountClass(StrEnum):
    ASSET = "asset"
    LIABILITY = "liability"


class AccountType(StrEnum):
    CHECKING = "checking"
    SAVINGS = "savings"
    CASH = "cash"
    BROKERAGE_CASH = "brokerage_cash"
    BROKERAGE = "brokerage"
    RETIREMENT = "retirement"
    CREDIT_CARD = "credit_card"
    LOAN = "loan"
    MORTGAGE = "mortgage"


class Direction(StrEnum):
    INFLOW = "inflow"
    OUTFLOW = "outflow"
    CONTRA_EXPENSE = "contra_expense"
    TRANSFER = "transfer"
    ADJUSTMENT = "adjustment"


class TxStatus(StrEnum):
    PENDING = "pending"
    POSTED = "posted"


class TransferStatus(StrEnum):
    MATCHED = "matched"
    UNMATCHED = "unmatched"
    N_A = "n_a"


class ReconStatus(StrEnum):
    PENDING = "pending"
    RECONCILED = "reconciled"
    MISMATCH = "mismatch"
    ACCEPTED_WITH_DELTA = "accepted_with_delta"


class KindHint(StrEnum):
    PURCHASE = "purchase"
    PAYMENT = "payment"
    REFUND = "refund"
    FEE = "fee"
    INTEREST = "interest"
    PRINCIPAL = "principal"
    CAPITALISED_INTEREST = "capitalised_interest"
    OTHER = "other"


class LedgerError(Exception):
    """Base error for deterministic ledger operations."""


class SplitError(LedgerError):
    """Raised when transaction splits do not sum to the parent amount."""


class AmountParseError(ValueError):
    """Raised when a textual currency amount cannot be parsed to exact integer cents."""


@dataclass(frozen=True, slots=True)
class ReconRow:
    amount_cents: int
    post_date: date
    status: TxStatus = TxStatus.POSTED
    kind_hint: KindHint = KindHint.OTHER


@dataclass(frozen=True, slots=True)
class StatementFacts:
    account_class: AccountClass
    account_type: AccountType
    opening_cents: int | None
    closing_cents: int | None
    rows: tuple[ReconRow, ...]
    summary: Mapping[str, int] | None = None


@dataclass(frozen=True, slots=True)
class ReconResult:
    status: ReconStatus = ReconStatus.PENDING
    expected_cents: int | None = None
    computed_cents: int | None = None
    delta_cents: int | None = None
    component_flags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PrevStatement:
    period_end: date
    closing_cents: int
    rows: tuple[ReconRow, ...] = ()


@dataclass(frozen=True, slots=True)
class OpeningResolution:
    opening_cents: int | None
    is_anchor: bool
    gap: bool


@dataclass(frozen=True, slots=True)
class TransferLine:
    line_id: str
    tx_id: str
    account_id: str
    account_type: AccountType
    post_date: date
    user_cents: int
    raw_description: str
    is_candidate: bool
    last4: str | None = None
    label: str = ""


@dataclass(frozen=True, slots=True)
class TransferMatchResult:
    pairs: tuple[tuple[str, str], ...]
    unmatched: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class EffectiveLine:
    tx_id: str
    split_id: str | None
    account_class: AccountClass
    status: TxStatus
    tx_date: date
    post_date: date
    category_id: str
    group_key: str
    direction: Direction
    transfer_status: TransferStatus
    amount_cents: int
    is_trusted: bool = True
    is_verified: bool = True


@dataclass(frozen=True, slots=True)
class CategorySpend:
    category_id: str
    group_key: str
    net_spend_cents: int


@dataclass(frozen=True, slots=True)
class CashFlowSummary:
    income_cents: int
    net_spend_cents: int
    unmatched_transfer_cents: int
    to_savings_cents: int
    matched_transfer_lines: int
    untrusted_line_count: int
    includes_untrusted: bool
    by_category: tuple[CategorySpend, ...]
