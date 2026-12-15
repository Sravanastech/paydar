"""Integer-cent Safe-to-Spend, recurring bills, payday, and budget engine (zero float/Decimal/div)."""

from __future__ import annotations

import calendar
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from paydar.ledger.cashflow import summarise
from paydar.ledger.models import (
    AccountClass,
    CategorySpend,
    Direction,
    EffectiveLine,
    TransferStatus,
    TxStatus,
)
from paydar.ledger.money import user_cents
from paydar.ledger.splits import SplitLine, expand_splits
from paydar.store.people import excluded_account_ids
from paydar.store.repos import (
    AccountRow,
    GoalRow,
    Repos,
    StatementRow,
    TransactionRow,
    TransactionSplitRow,
)
from paydar.store.vault import Vault

_LIQUID_ACCOUNT_TYPES = frozenset({"checking", "savings", "cash"})
_P2P_CATEGORY_IDS = frozenset(
    {
        "p2p_zelle",
        "p2p_venmo",
        "p2p_cashapp_paypal",
        "p2p_reimbursement",
    }
)
_DEFAULT_FALLBACK_PAYDAY_DAYS = 14
_STALE_STATEMENT_DAYS = 35
_MIN_RECURRING_OCCURRENCES = 2
_BILL_MIN_CADENCE_DAYS = 12
_BILL_MAX_CADENCE_DAYS = 35
_PAYDAY_MIN_CADENCE_DAYS = 6
_PAYDAY_MAX_CADENCE_DAYS = 35
_PAYCHECK_FALLBACK_MIN_CENTS = 50_000
_VARIANCE_BASE_PCT = 100
_VARIANCE_MAX_PCT = 115
_BUDGET_WARN_PCT = 80
_BUDGET_EXCEEDED_PCT = 100
_YEAR_MONTH_PARTS = 2
_YEAR_DIGITS = 4
_MONTH_DIGITS = 2
_MAX_MONTH = 12
_ROLLING_WINDOW_OFFSET_DAYS = 29


@dataclass(frozen=True, slots=True)
class AccountBalance:
    """Latest known closing balance for a single account."""

    account_id: str
    display_label: str
    account_type: str
    account_class: str
    balance_cents: int
    as_of: str


@dataclass(frozen=True, slots=True)
class RecurringBill:
    """Detected recurring outflow obligation."""

    merchant: str
    cadence_days: int
    expected_cents: int
    next_due_date: date
    occurrences: int
    category_id: str


@dataclass(frozen=True, slots=True)
class PaydayEstimate:
    """Estimated next payday and paycheck amount."""

    next_payday: date
    cadence_days: int
    expected_paycheck_cents: int
    source: str


@dataclass(frozen=True, slots=True)
class BudgetProgress:
    """Category budget utilization in exact integer cents and integer percentage."""

    category_id: str
    limit_cents: int
    spent_cents: int
    remaining_cents: int
    pct_used: int
    status: str


@dataclass(frozen=True, slots=True)
class SafeToSpendSnapshot:
    """Detailed Safe-to-Spend calculation with payday, bills, and provisional flags."""

    as_of_date: date
    liquid_balance_cents: int
    next_payday: date
    days_until_payday: int
    recurring_series: tuple[RecurringBill, ...]
    upcoming_bills: tuple[RecurringBill, ...]
    upcoming_bills_cents: int
    savings_goal_cents: int
    buffer_cents: int
    safe_to_spend_cents: int
    daily_allowance_cents: int
    is_provisional: bool
    provisional_reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CashFlowBreakdown:
    """Exact integer-cent cash-flow breakdown for reconciliation transparency."""

    salary_cents: int = 0
    other_income_cents: int = 0
    expenses_cents: int = 0
    p2p_net_cents: int = 0
    net_cash_flow_cents: int = 0
    transfers_excluded_cents: int = 0
    files_count: int = 0


@dataclass(frozen=True, slots=True)
class SafeToSpendReport:
    """Exact integer-cent dashboard snapshot and Safe-to-Spend summary."""

    safe_to_spend_cents: int
    liquid_balance_cents: int
    upcoming_bills_cents: int
    provisional: bool
    as_of: str
    income_cents: int
    net_spend_cents: int
    by_category: tuple[CategorySpend, ...]
    account_balances: tuple[AccountBalance, ...]
    breakdown: CashFlowBreakdown = field(default_factory=CashFlowBreakdown)


def _int_median(values: Sequence[int]) -> int:
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) // 2


def _within_variance(amounts: Sequence[int]) -> bool:
    low = min(amounts)
    high = max(amounts)
    if low <= 0:
        return False
    return high * _VARIANCE_BASE_PCT <= low * _VARIANCE_MAX_PCT


def _latest_statement_by_account(
    statements: Sequence[StatementRow], *, with_balance: bool = True
) -> dict[str, StatementRow]:
    """Each account's newest statement; by default the newest that states a balance.

    A newer file without one (a CSV with no balance column, a QFX whose balance date is
    not trusted) must not hide the account's last known balance. Pass
    ``with_balance=False`` to ask when the account's data was last refreshed at all.
    """
    latest: dict[str, StatementRow] = {}
    for stmt in statements:
        if with_balance and stmt.closing_balance_cents is None:
            continue
        prev = latest.get(stmt.account_id)
        if prev is None or (stmt.period_end, stmt.created_at) > (prev.period_end, prev.created_at):
            latest[stmt.account_id] = stmt
    return latest


def detect_recurring_bills(
    transactions: Sequence[TransactionRow],
    *,
    as_of: date,
) -> tuple[RecurringBill, ...]:
    """Detect recurring outflow merchants with consistent cadence and amount."""
    grouped: dict[str, list[tuple[date, int, str]]] = {}
    for tx in transactions:
        if tx.status != "posted" or tx.direction != "outflow":
            continue
        merchant = tx.normalized_merchant.strip().upper()
        if not merchant:
            continue
        spend_cents = abs(tx.amount_cents)
        if spend_cents <= 0:
            continue
        grouped.setdefault(merchant, []).append(
            (date.fromisoformat(tx.post_date), spend_cents, tx.category_id)
        )

    detected: list[RecurringBill] = []
    for merchant, entries in grouped.items():
        if len(entries) < _MIN_RECURRING_OCCURRENCES:
            continue
        entries.sort(key=lambda item: item[0])
        amounts = [amt for _, amt, _ in entries]
        if not _within_variance(amounts):
            continue

        dates = [dt for dt, _, _ in entries]
        gaps = [(dates[i] - dates[i - 1]).days for i in range(1, len(dates))]
        positive_gaps = [g for g in gaps if g > 0]
        if not positive_gaps:
            continue

        cadence_days = _int_median(positive_gaps)
        if cadence_days < _BILL_MIN_CADENCE_DAYS or cadence_days > _BILL_MAX_CADENCE_DAYS:
            continue

        expected_cents = _int_median(amounts)
        next_due = dates[-1] + timedelta(days=cadence_days)
        while next_due <= as_of:
            next_due = next_due + timedelta(days=cadence_days)

        detected.append(
            RecurringBill(
                merchant=merchant,
                cadence_days=cadence_days,
                expected_cents=expected_cents,
                next_due_date=next_due,
                occurrences=len(entries),
                category_id=entries[-1][2],
            )
        )

    detected.sort(key=lambda b: (b.next_due_date, b.merchant))
    return tuple(detected)


def _detect_paycheck_series(
    candidates: Sequence[TransactionRow],
    *,
    as_of: date,
) -> PaydayEstimate | None:
    grouped: dict[str, list[tuple[date, int]]] = {}
    for tx in candidates:
        merchant = tx.normalized_merchant.strip().upper() or "PAYROLL"
        grouped.setdefault(merchant, []).append(
            (date.fromisoformat(tx.post_date), abs(tx.amount_cents))
        )

    best: tuple[int, date, int, int] | None = None
    for entries in grouped.values():
        if len(entries) < _MIN_RECURRING_OCCURRENCES:
            continue
        entries.sort(key=lambda item: item[0])
        dates = [dt for dt, _ in entries]
        gaps = [(dates[i] - dates[i - 1]).days for i in range(1, len(dates))]
        positive_gaps = [g for g in gaps if g > 0]
        if not positive_gaps:
            continue
        cadence_days = _int_median(positive_gaps)
        if cadence_days < _PAYDAY_MIN_CADENCE_DAYS or cadence_days > _PAYDAY_MAX_CADENCE_DAYS:
            continue
        amounts = [amt for _, amt in entries]
        expected_cents = _int_median(amounts)
        next_payday = dates[-1] + timedelta(days=cadence_days)
        while next_payday <= as_of:
            next_payday = next_payday + timedelta(days=cadence_days)
        rank = (len(entries), dates[-1], cadence_days, expected_cents)
        if best is None or (rank[0], rank[1]) > (best[0], best[1]):
            best = (len(entries), next_payday, cadence_days, expected_cents)

    if best is None:
        return None
    _, next_payday, cadence_days, expected_cents = best
    return PaydayEstimate(
        next_payday=next_payday,
        cadence_days=cadence_days,
        expected_paycheck_cents=expected_cents,
        source="detected",
    )


def estimate_next_payday(
    transactions: Sequence[TransactionRow],
    *,
    as_of: date,
    checking_account_ids: set[str] | frozenset[str] | None = None,
    fallback_days: int = _DEFAULT_FALLBACK_PAYDAY_DAYS,
) -> PaydayEstimate:
    """Estimate next payday from recurring paychecks or checking inflows."""
    paycheck_txs = [
        tx
        for tx in transactions
        if tx.status == "posted"
        and tx.direction == "inflow"
        and tx.category_id == "income_paycheck"
        and tx.amount_cents > 0
    ]
    found = _detect_paycheck_series(paycheck_txs, as_of=as_of)
    if found is not None:
        return found

    if checking_account_ids:
        fallback_inflows = [
            tx
            for tx in transactions
            if tx.status == "posted"
            and tx.direction == "inflow"
            and tx.account_id in checking_account_ids
            and tx.amount_cents >= _PAYCHECK_FALLBACK_MIN_CENTS
        ]
        found = _detect_paycheck_series(fallback_inflows, as_of=as_of)
        if found is not None:
            return found

    return PaydayEstimate(
        next_payday=as_of + timedelta(days=fallback_days),
        cadence_days=fallback_days,
        expected_paycheck_cents=0,
        source="fallback",
    )


def active_goal_contributions_cents(goals: Sequence[GoalRow]) -> int:
    """Sum of active goals' monthly contributions: the Safe-to-Spend savings set-aside."""
    return sum(g.monthly_contribution_cents for g in goals if not g.archived)


def compute_safe_to_spend(  # noqa: PLR0913
    *,
    accounts: Sequence[AccountRow],
    statements: Sequence[StatementRow],
    transactions: Sequence[TransactionRow],
    as_of: date,
    savings_goal_cents: int = 0,
    buffer_cents: int = 0,
) -> SafeToSpendSnapshot:
    """Compute Safe-to-Spend snapshot in exact integer cents."""
    latest_by_account = _latest_statement_by_account(statements)
    checking_ids = {a.account_id for a in accounts if a.is_active and a.account_type == "checking"}

    liquid_balance_cents = 0
    provisional_reasons: list[str] = []

    for acct in accounts:
        if not acct.is_active or not acct.include_in_sts:
            continue
        if acct.account_class != "asset" or acct.account_type not in _LIQUID_ACCOUNT_TYPES:
            continue
        latest_stmt = latest_by_account.get(acct.account_id)
        if latest_stmt is None or latest_stmt.closing_balance_cents is None:
            continue
        liquid_balance_cents += latest_stmt.closing_balance_cents
        if latest_stmt.recon_status == "mismatch":
            provisional_reasons.append(f"{acct.display_label}: statement reconciliation mismatch")
        age_days = (as_of - date.fromisoformat(latest_stmt.period_end)).days
        if age_days > _STALE_STATEMENT_DAYS:
            provisional_reasons.append(f"{acct.display_label}: statement data is stale")

    if not statements:
        provisional_reasons.append("No statements imported yet")

    payday = estimate_next_payday(
        transactions,
        as_of=as_of,
        checking_account_ids=checking_ids,
    )
    days_until_payday = max(1, (payday.next_payday - as_of).days)

    recurring_series = detect_recurring_bills(transactions, as_of=as_of)
    upcoming_bills = tuple(
        bill for bill in recurring_series if as_of < bill.next_due_date <= payday.next_payday
    )
    upcoming_bills_cents = sum(b.expected_cents for b in upcoming_bills)

    safe_to_spend_cents = (
        liquid_balance_cents - upcoming_bills_cents - savings_goal_cents - buffer_cents
    )
    daily_allowance_cents = max(0, safe_to_spend_cents) // days_until_payday

    return SafeToSpendSnapshot(
        as_of_date=as_of,
        liquid_balance_cents=liquid_balance_cents,
        next_payday=payday.next_payday,
        days_until_payday=days_until_payday,
        recurring_series=recurring_series,
        upcoming_bills=upcoming_bills,
        upcoming_bills_cents=upcoming_bills_cents,
        savings_goal_cents=savings_goal_cents,
        buffer_cents=buffer_cents,
        safe_to_spend_cents=safe_to_spend_cents,
        daily_allowance_cents=daily_allowance_cents,
        is_provisional=len(provisional_reasons) > 0,
        provisional_reasons=tuple(provisional_reasons),
    )


def compute_budget_progress(
    *,
    budgets: Sequence[tuple[str, int]],
    spend_by_category: Mapping[str, int],
    carry_by_category: Mapping[str, int] | None = None,
) -> tuple[BudgetProgress, ...]:
    """Compute exact integer-cent budget utilization and status for each category.

    ``carry_by_category`` adds a rollover carry (negative for overspend) to each limit, so
    ``remaining = limit + carry - spent``; without it the behaviour is unchanged.
    """
    carries = carry_by_category or {}
    results: list[BudgetProgress] = []
    for category_id, limit_cents in budgets:
        spent_cents = spend_by_category.get(category_id, 0)
        funded_cents = limit_cents + carries.get(category_id, 0)
        remaining_cents = funded_cents - spent_cents
        if funded_cents > 0:
            pct_used = (spent_cents * _BUDGET_EXCEEDED_PCT) // funded_cents
        elif carries and (spent_cents > 0 or funded_cents < 0):
            pct_used = _BUDGET_EXCEEDED_PCT
        else:
            pct_used = 0
        if pct_used >= _BUDGET_EXCEEDED_PCT:
            status = "exceeded"
        elif pct_used >= _BUDGET_WARN_PCT:
            status = "warning"
        else:
            status = "ok"
        results.append(
            BudgetProgress(
                category_id=category_id,
                limit_cents=limit_cents,
                spent_cents=spent_cents,
                remaining_cents=remaining_cents,
                pct_used=pct_used,
                status=status,
            )
        )
    return tuple(results)


def _build_effective_lines(
    transactions: Sequence[TransactionRow],
    accounts_by_id: Mapping[str, AccountRow],
    group_by_category: Mapping[str, str],
    recon_by_statement: Mapping[str, str],
) -> list[EffectiveLine]:
    lines: list[EffectiveLine] = []
    for tx in transactions:
        acct = accounts_by_id.get(tx.account_id)
        if acct is None:
            continue
        recon_status = recon_by_statement.get(tx.statement_id, "pending")
        lines.append(
            EffectiveLine(
                tx_id=tx.tx_id,
                split_id=None,
                account_class=AccountClass(acct.account_class),
                status=TxStatus(tx.status),
                tx_date=date.fromisoformat(tx.tx_date),
                post_date=date.fromisoformat(tx.post_date),
                category_id=tx.category_id,
                group_key=group_by_category.get(tx.category_id, "unassigned"),
                direction=Direction(tx.direction),
                transfer_status=TransferStatus(tx.transfer_status),
                amount_cents=tx.amount_cents,
                is_trusted=recon_status != "mismatch",
                is_verified=recon_status == "reconciled",
            )
        )
    return lines


def _resolve_period_bounds(
    period: str | None,
    min_tx_date: date,
    max_tx_date: date,
) -> tuple[date, date]:
    """Resolve dashboard period string into inclusive [start, end] date bounds."""
    if period is None or period == "30d":
        return max_tx_date - timedelta(days=_ROLLING_WINDOW_OFFSET_DAYS), max_tx_date
    if period == "all":
        return min_tx_date, max_tx_date
    parts = period.split("-")
    if (
        len(parts) == _YEAR_MONTH_PARTS
        and len(parts[0]) == _YEAR_DIGITS
        and len(parts[1]) == _MONTH_DIGITS
    ):
        year_str, month_str = parts
        if year_str.isdigit() and month_str.isdigit():
            year = int(year_str)
            month = int(month_str)
            if 1 <= month <= _MAX_MONTH:
                last_day = calendar.monthrange(year, month)[1]
                return date(year, month, 1), date(year, month, last_day)
    return max_tx_date - timedelta(days=_ROLLING_WINDOW_OFFSET_DAYS), max_tx_date


def _compute_cashflow_breakdown(
    lines: Sequence[EffectiveLine],
    *,
    start: date,
    end: date,
    include_untrusted: bool,
    files_count: int,
) -> CashFlowBreakdown:
    """Compute exact integer-cent breakdown matching ledger.cashflow.summarise()."""
    salary_cents = 0
    other_income_cents = 0
    expenses_cents = 0
    p2p_net_cents = 0
    transfers_excluded_cents = 0

    for line in lines:
        if line.tx_date < start or line.tx_date > end:
            continue
        if not line.is_trusted and not include_untrusted:
            continue

        signed_user = user_cents(line.account_class, line.amount_cents)
        is_transfer = (
            line.direction is Direction.TRANSFER
            or line.group_key == "transfer"
            or line.category_id == "internal_transfer"
        )
        if is_transfer:
            transfers_excluded_cents += abs(line.amount_cents)
            continue

        if line.direction is Direction.INFLOW and line.group_key in ("income", "unassigned"):
            if line.category_id == "income_paycheck":
                salary_cents += signed_user
            else:
                other_income_cents += signed_user
        elif line.direction in (Direction.INFLOW, Direction.OUTFLOW, Direction.CONTRA_EXPENSE):
            spend_delta = -signed_user
            if line.category_id in _P2P_CATEGORY_IDS:
                p2p_net_cents += spend_delta
            else:
                expenses_cents += spend_delta

    net_cash_flow_cents = (salary_cents + other_income_cents) - (
        expenses_cents + max(0, p2p_net_cents)
    )
    return CashFlowBreakdown(
        salary_cents=salary_cents,
        other_income_cents=other_income_cents,
        expenses_cents=expenses_cents,
        p2p_net_cents=p2p_net_cents,
        net_cash_flow_cents=net_cash_flow_cents,
        transfers_excluded_cents=transfers_excluded_cents,
        files_count=files_count,
    )


def split_lines_by_tx(
    splits: Sequence[TransactionSplitRow], group_by_category: Mapping[str, str]
) -> dict[str, list[SplitLine]]:
    """Group stored splits per transaction as ledger SplitLines (so every aggregate honours splits)."""
    out: dict[str, list[SplitLine]] = {}
    for s in splits:
        out.setdefault(s.tx_id, []).append(
            SplitLine(
                split_id=s.split_id,
                category_id=s.category_id,
                group_key=group_by_category.get(s.category_id, "unassigned"),
                amount_cents=s.amount_cents,
            )
        )
    return out


def compute_dashboard_insights(
    vault: Vault,
    *,
    today: date | None = None,
    period: str | None = None,
) -> SafeToSpendReport:
    """Compute Safe-to-Spend, liquid balances, upcoming bills, and period cash flow."""
    with vault.read() as conn:
        repos = Repos(conn)
        excluded = excluded_account_ids(repos)
        accounts = [
            a for a in repos.list_accounts(active_only=True) if a.account_id not in excluded
        ]
        categories = repos.list_categories(active_only=False)
        statements = [s for s in repos.list_statements() if s.account_id not in excluded]
        transactions = [t for t in repos.list_transactions() if t.account_id not in excluded]
        goals = repos.list_goals()
        split_rows = repos.list_all_transaction_splits()

    accounts_by_id = {a.account_id: a for a in accounts}
    group_by_category = {c.category_id: (c.group_key or "unassigned") for c in categories}
    recon_by_statement = {s.statement_id: s.recon_status for s in statements}
    latest_by_account = _latest_statement_by_account(statements)
    files_count = len({s.file_sha256 for s in statements if s.file_sha256})

    if today is not None:
        as_of_date = today
    elif statements:
        as_of_date = max(date.fromisoformat(s.period_end) for s in statements)
    elif transactions:
        as_of_date = max(date.fromisoformat(t.post_date) for t in transactions)
    else:
        as_of_date = datetime.now(UTC).date()

    snapshot = compute_safe_to_spend(
        accounts=accounts,
        statements=statements,
        transactions=transactions,
        as_of=as_of_date,
        savings_goal_cents=active_goal_contributions_cents(goals),
    )

    balances: list[AccountBalance] = []
    for acct in accounts:
        latest_stmt = latest_by_account.get(acct.account_id)
        if latest_stmt is None or latest_stmt.closing_balance_cents is None:
            continue
        balances.append(
            AccountBalance(
                account_id=acct.account_id,
                display_label=acct.display_label,
                account_type=acct.account_type,
                account_class=acct.account_class,
                balance_cents=latest_stmt.closing_balance_cents,
                as_of=latest_stmt.period_end,
            )
        )

    provisional = (
        (len(statements) == 0)
        or any(s.recon_status == "mismatch" for s in statements)
        or snapshot.is_provisional
    )

    if transactions:
        tx_dates = [date.fromisoformat(t.tx_date) for t in transactions]
        min_tx_date = min(tx_dates)
        max_tx_date = max(tx_dates)
        period_start, period_end = _resolve_period_bounds(period, min_tx_date, max_tx_date)
        effective_lines = _build_effective_lines(
            transactions,
            accounts_by_id,
            group_by_category,
            recon_by_statement,
        )
        splits = split_lines_by_tx(split_rows, group_by_category)
        cashflow = summarise(effective_lines, start=period_start, end=period_end, splits=splits)
        if not cashflow.by_category and cashflow.untrusted_line_count > 0:
            cashflow = summarise(
                effective_lines,
                start=period_start,
                end=period_end,
                include_untrusted=True,
                splits=splits,
            )
        income_cents = cashflow.income_cents
        net_spend_cents = cashflow.net_spend_cents
        by_category = cashflow.by_category
        breakdown = _compute_cashflow_breakdown(
            list(expand_splits(effective_lines, splits)),
            start=period_start,
            end=period_end,
            include_untrusted=cashflow.includes_untrusted,
            files_count=files_count,
        )
    else:
        income_cents = 0
        net_spend_cents = 0
        by_category = ()
        breakdown = CashFlowBreakdown(files_count=files_count)

    return SafeToSpendReport(
        safe_to_spend_cents=max(0, snapshot.safe_to_spend_cents),
        liquid_balance_cents=snapshot.liquid_balance_cents,
        upcoming_bills_cents=snapshot.upcoming_bills_cents,
        provisional=provisional,
        as_of=as_of_date.isoformat(),
        income_cents=income_cents,
        net_spend_cents=net_spend_cents,
        by_category=by_category,
        account_balances=tuple(balances),
        breakdown=breakdown,
    )
