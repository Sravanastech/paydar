"""Financial Advisor Pro Planner: net worth, subscriptions audit, debt payoff, budgets, and local Q&A."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from paydar.advisor.engine import (
    compute_financial_health,
)
from paydar.advisor.engine import (
    monthly_gross_cents as _engine_monthly_gross_cents,
)
from paydar.advisor.engine import (
    monthly_pretax_savings_cents as _engine_monthly_pretax_savings_cents,
)
from paydar.advisor.transactions import TransactionView, query_transactions
from paydar.insights.safe_to_spend import (
    compute_budget_progress,
    compute_dashboard_insights,
    detect_recurring_bills,
)
from paydar.store.repos import PayrollProfileRow, Repos, StatementRow, TransactionRow
from paydar.store.vault import Vault

_CENTS_PER_DOLLAR = 100
_DAYS_PER_MONTH = 30
_DAYS_PER_YEAR = 365
_MONTHS_PER_YEAR = 12
_MONTHLY_CADENCE_MIN = 25
_MONTHLY_CADENCE_MAX = 35
_MIN_MULTI_OCCURRENCES = 2
_MAX_PAYOFF_MONTHS = 600
_MONTHLY_INTEREST_ROUNDING = 60_000
_MONTHLY_INTEREST_DIVISOR = 120_000
_TOP_CATEGORIES_LIMIT = 3
_TOP_SUBSCRIPTIONS_LIMIT = 5

_SUBSCRIPTION_CATEGORIES = frozenset(
    {
        "sub_ai_tools",
        "sub_software_cloud",
        "sub_memberships",
        "sub_news_media",
        "sub_smart_home",
        "ent_streaming",
    }
)


@dataclass(frozen=True, slots=True)
class AccountWorth:
    """Latest known closing balance for an active account."""

    account_id: str
    display_label: str
    account_class: str
    account_type: str
    balance_cents: int
    as_of: str


@dataclass(frozen=True, slots=True)
class NetWorthReport:
    """Exact integer-cent net worth snapshot across active accounts."""

    as_of: str
    total_assets_cents: int
    total_liabilities_cents: int
    net_worth_cents: int
    accounts: tuple[AccountWorth, ...]


@dataclass(frozen=True, slots=True)
class SubscriptionEntry:
    """Recurring bill or subscription-category outflow with price-change tracking."""

    merchant: str
    category_id: str
    cadence_days: int
    last_amount_cents: int
    monthly_equivalent_cents: int
    annual_equivalent_cents: int
    next_due_date: str
    occurrences: int
    price_change_cents: int


@dataclass(frozen=True, slots=True)
class SubscriptionsAudit:
    """Aggregated audit of recurring bills, subscriptions, and detected price hikes."""

    items: tuple[SubscriptionEntry, ...]
    total_monthly_cents: int
    total_annual_cents: int
    price_hike_count: int


@dataclass(frozen=True, slots=True)
class DebtInput:
    """Single debt obligation specified in exact integer cents and APR basis points."""

    name: str
    balance_cents: int
    apr_bps: int
    min_payment_cents: int


@dataclass(frozen=True, slots=True)
class DebtStrategyResult:
    """Exact integer-cent payoff outcome for a single debt strategy."""

    strategy: Literal["avalanche", "snowball"]
    months_to_payoff: int
    total_interest_cents: int
    total_paid_cents: int
    payoff_order: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DebtPlanComparison:
    """Side-by-side comparison of Debt Avalanche vs. Debt Snowball."""

    avalanche: DebtStrategyResult
    snowball: DebtStrategyResult
    interest_saved_by_avalanche_cents: int
    months_saved_by_avalanche: int


@dataclass(frozen=True, slots=True)
class GroundedAnswer:
    """Deterministic, zero-hallucination offline answer grounded in vault ledger facts."""

    answer: str
    facts_used: tuple[str, ...]
    offline: bool = True


def _format_usd(cents: int) -> str:
    """Format exact integer cents as a USD string without floating-point math."""
    sign = "-" if cents < 0 else ""
    mag = abs(cents)
    dollars = mag // _CENTS_PER_DOLLAR
    rem = mag % _CENTS_PER_DOLLAR
    return f"{sign}${dollars:,}.{rem:02d}"


def _int_median(values: Sequence[int]) -> int:
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) // 2


def _latest_statement_by_account(statements: Sequence[StatementRow]) -> dict[str, StatementRow]:
    latest: dict[str, StatementRow] = {}
    for stmt in statements:
        prev = latest.get(stmt.account_id)
        if prev is None or (stmt.period_end, stmt.created_at) > (prev.period_end, prev.created_at):
            latest[stmt.account_id] = stmt
    return latest


def _resolve_as_of_date(
    statements: Sequence[StatementRow],
    transactions: Sequence[TransactionRow],
) -> date:
    if statements:
        return max(date.fromisoformat(s.period_end) for s in statements)
    if transactions:
        return max(date.fromisoformat(t.post_date) for t in transactions)
    return datetime.now(UTC).date()


def _equivalents_cents(amount_cents: int, cadence_days: int) -> tuple[int, int]:
    """Compute exact integer monthly and annual equivalents for a cadence."""
    if _MONTHLY_CADENCE_MIN <= cadence_days <= _MONTHLY_CADENCE_MAX:
        return amount_cents, amount_cents * _MONTHS_PER_YEAR
    safe_cadence = max(1, cadence_days)
    monthly = (amount_cents * _DAYS_PER_MONTH + safe_cadence // 2) // safe_cadence
    annual = (amount_cents * _DAYS_PER_YEAR + safe_cadence // 2) // safe_cadence
    return monthly, annual


def compute_net_worth(vault: Vault) -> NetWorthReport:
    """Compute exact integer-cent net worth from active accounts and manual balances."""
    with vault.read() as conn:
        repos = Repos(conn)
        accounts = repos.list_accounts(active_only=True)
        statements = repos.list_statements()
        manual_balances = repos.list_manual_balances()

    latest_by_account = _latest_statement_by_account(statements)
    account_worths: list[AccountWorth] = []
    total_assets_cents = 0
    total_liabilities_cents = 0

    for acct in accounts:
        latest_stmt = latest_by_account.get(acct.account_id)
        if latest_stmt is None or latest_stmt.closing_balance_cents is None:
            continue
        bal = latest_stmt.closing_balance_cents
        account_worths.append(
            AccountWorth(
                account_id=acct.account_id,
                display_label=acct.display_label,
                account_class=acct.account_class,
                account_type=acct.account_type,
                balance_cents=bal,
                as_of=latest_stmt.period_end,
            )
        )
        if acct.account_class == "asset":
            total_assets_cents += bal
        elif acct.account_class == "liability":
            total_liabilities_cents += abs(bal)

    for item in manual_balances:
        account_worths.append(
            AccountWorth(
                account_id=item.item_id,
                display_label=item.label,
                account_class=item.item_class,
                account_type=item.item_type,
                balance_cents=item.balance_cents,
                as_of=item.updated_at[:10],
            )
        )
        if item.item_class == "asset":
            total_assets_cents += item.balance_cents
        elif item.item_class == "liability":
            total_liabilities_cents += abs(item.balance_cents)

    as_of = (
        max(item.as_of for item in account_worths)
        if account_worths
        else datetime.now(UTC).date().isoformat()
    )
    return NetWorthReport(
        as_of=as_of,
        total_assets_cents=total_assets_cents,
        total_liabilities_cents=total_liabilities_cents,
        net_worth_cents=total_assets_cents - total_liabilities_cents,
        accounts=tuple(account_worths),
    )


def monthly_pretax_savings_cents(profile: PayrollProfileRow) -> int:
    """Compute exact integer-cent monthly pre-tax 401(k) + HSA savings from payroll profile."""
    return _engine_monthly_pretax_savings_cents(profile)


def monthly_gross_cents(profile: PayrollProfileRow) -> int:
    """Compute exact integer-cent monthly gross pay from payroll profile."""
    return _engine_monthly_gross_cents(profile)


def list_debt_inputs_from_vault(vault: Vault) -> list[DebtInput]:
    """Return manual liability balances as DebtInput records for payoff simulation."""
    with vault.read() as conn:
        manual_balances = Repos(conn).list_manual_balances()
    return [
        DebtInput(
            name=item.label,
            balance_cents=item.balance_cents,
            apr_bps=item.apr_bps,
            min_payment_cents=item.min_payment_cents,
        )
        for item in manual_balances
        if item.item_class == "liability" and item.balance_cents > 0
    ]


def _group_posted_outflows(
    transactions: Sequence[TransactionRow],
) -> dict[str, list[tuple[date, str, int, str]]]:
    grouped: dict[str, list[tuple[date, str, int, str]]] = {}
    for tx in transactions:
        if tx.status != "posted" or tx.direction != "outflow":
            continue
        merchant = tx.normalized_merchant.strip().upper()
        if not merchant:
            continue
        amount_cents = abs(tx.amount_cents)
        if amount_cents <= 0:
            continue
        grouped.setdefault(merchant, []).append(
            (date.fromisoformat(tx.post_date), tx.tx_id, amount_cents, tx.category_id)
        )
    for entries in grouped.values():
        entries.sort(key=lambda item: (item[0], item[1]))
    return grouped


def _advance_next_due(last_date: date, cadence_days: int, as_of: date) -> date:
    step = max(1, cadence_days)
    next_due = last_date + timedelta(days=step)
    while next_due <= as_of:
        next_due = next_due + timedelta(days=step)
    return next_due


def compute_subscriptions_audit(vault: Vault) -> SubscriptionsAudit:
    """Detect recurring bills and subscription-category charges, flagging price hikes."""
    with vault.read() as conn:
        repos = Repos(conn)
        statements = repos.list_statements()
        transactions = repos.list_transactions()

    as_of_date = _resolve_as_of_date(statements, transactions)
    grouped = _group_posted_outflows(transactions)
    recurring_bills = detect_recurring_bills(transactions, as_of=as_of_date)

    items: list[SubscriptionEntry] = []
    seen_merchants: set[str] = set()

    for bill in recurring_bills:
        entries = grouped.get(bill.merchant, [])
        if not entries:
            continue
        last_amount = entries[-1][2]
        price_change = last_amount - entries[-2][2] if len(entries) >= _MIN_MULTI_OCCURRENCES else 0
        monthly_eq, annual_eq = _equivalents_cents(last_amount, bill.cadence_days)
        items.append(
            SubscriptionEntry(
                merchant=bill.merchant,
                category_id=bill.category_id,
                cadence_days=bill.cadence_days,
                last_amount_cents=last_amount,
                monthly_equivalent_cents=monthly_eq,
                annual_equivalent_cents=annual_eq,
                next_due_date=bill.next_due_date.isoformat(),
                occurrences=len(entries),
                price_change_cents=price_change,
            )
        )
        seen_merchants.add(bill.merchant)

    for merchant, entries in grouped.items():
        if merchant in seen_merchants:
            continue
        sub_entries = [e for e in entries if e[3] in _SUBSCRIPTION_CATEGORIES]
        if not sub_entries:
            continue
        last_date, _, last_amount, category_id = sub_entries[-1]
        if len(sub_entries) >= _MIN_MULTI_OCCURRENCES:
            gaps = [
                (sub_entries[i][0] - sub_entries[i - 1][0]).days for i in range(1, len(sub_entries))
            ]
            positive_gaps = [g for g in gaps if g > 0]
            cadence_days = _int_median(positive_gaps) if positive_gaps else _DAYS_PER_MONTH
            price_change = last_amount - sub_entries[-2][2]
        else:
            cadence_days = _DAYS_PER_MONTH
            price_change = 0
        monthly_eq, annual_eq = _equivalents_cents(last_amount, cadence_days)
        next_due = _advance_next_due(last_date, cadence_days, as_of_date)
        items.append(
            SubscriptionEntry(
                merchant=merchant,
                category_id=category_id,
                cadence_days=cadence_days,
                last_amount_cents=last_amount,
                monthly_equivalent_cents=monthly_eq,
                annual_equivalent_cents=annual_eq,
                next_due_date=next_due.isoformat(),
                occurrences=len(sub_entries),
                price_change_cents=price_change,
            )
        )

    items.sort(key=lambda item: (-item.monthly_equivalent_cents, item.merchant))
    return SubscriptionsAudit(
        items=tuple(items),
        total_monthly_cents=sum(i.monthly_equivalent_cents for i in items),
        total_annual_cents=sum(i.annual_equivalent_cents for i in items),
        price_hike_count=sum(1 for i in items if i.price_change_cents > 0),
    )


@dataclass(slots=True)
class _WorkingDebt:
    name: str
    balance_cents: int
    apr_bps: int
    min_payment_cents: int


def _select_target_debt(
    active: list[_WorkingDebt],
    strategy: Literal["avalanche", "snowball"],
) -> _WorkingDebt:
    if strategy == "avalanche":
        return min(active, key=lambda d: (-d.apr_bps, d.balance_cents, d.name))
    return min(active, key=lambda d: (d.balance_cents, -d.apr_bps, d.name))


def _simulate_debt_strategy(
    debts: Sequence[DebtInput],
    *,
    extra_monthly_cents: int,
    strategy: Literal["avalanche", "snowball"],
) -> DebtStrategyResult:
    working = [
        _WorkingDebt(
            name=d.name,
            balance_cents=d.balance_cents,
            apr_bps=max(0, d.apr_bps),
            min_payment_cents=max(0, d.min_payment_cents),
        )
        for d in debts
        if d.balance_cents > 0
    ]
    if not working:
        return DebtStrategyResult(
            strategy=strategy,
            months_to_payoff=0,
            total_interest_cents=0,
            total_paid_cents=0,
            payoff_order=(),
        )

    monthly_budget = sum(d.min_payment_cents for d in working) + max(0, extra_monthly_cents)
    total_interest_cents = 0
    total_paid_cents = 0
    payoff_order: list[str] = []
    months = 0

    for month in range(1, _MAX_PAYOFF_MONTHS + 1):
        active = [d for d in working if d.balance_cents > 0]
        if not active:
            break
        months = month

        for debt in active:
            interest = (
                debt.balance_cents * debt.apr_bps + _MONTHLY_INTEREST_ROUNDING
            ) // _MONTHLY_INTEREST_DIVISOR
            debt.balance_cents += interest
            total_interest_cents += interest

        spent_this_month = 0
        for debt in active:
            pay = min(debt.balance_cents, debt.min_payment_cents)
            debt.balance_cents -= pay
            total_paid_cents += pay
            spent_this_month += pay
            if debt.balance_cents == 0:
                payoff_order.append(debt.name)

        remaining_budget = monthly_budget - spent_this_month
        while remaining_budget > 0:
            still_active = [d for d in working if d.balance_cents > 0]
            if not still_active:
                break
            target = _select_target_debt(still_active, strategy)
            extra_pay = min(target.balance_cents, remaining_budget)
            target.balance_cents -= extra_pay
            total_paid_cents += extra_pay
            remaining_budget -= extra_pay
            if target.balance_cents == 0:
                payoff_order.append(target.name)

        if not any(d.balance_cents > 0 for d in working):
            break

    return DebtStrategyResult(
        strategy=strategy,
        months_to_payoff=months,
        total_interest_cents=total_interest_cents,
        total_paid_cents=total_paid_cents,
        payoff_order=tuple(payoff_order),
    )


def compare_debt_strategies(
    debts: Sequence[DebtInput],
    *,
    extra_monthly_cents: int = 0,
) -> DebtPlanComparison:
    """Compare Debt Avalanche (highest APR) vs. Debt Snowball (lowest balance) in exact cents."""
    avalanche = _simulate_debt_strategy(
        debts,
        extra_monthly_cents=extra_monthly_cents,
        strategy="avalanche",
    )
    snowball = _simulate_debt_strategy(
        debts,
        extra_monthly_cents=extra_monthly_cents,
        strategy="snowball",
    )
    return DebtPlanComparison(
        avalanche=avalanche,
        snowball=snowball,
        interest_saved_by_avalanche_cents=(
            snowball.total_interest_cents - avalanche.total_interest_cents
        ),
        months_saved_by_avalanche=snowball.months_to_payoff - avalanche.months_to_payoff,
    )


def upsert_budget(
    vault: Vault,
    category_id: str,
    limit_cents: int,
    period_kind: str = "month",
) -> None:
    """Create or update a category spending budget in exact integer cents."""
    if limit_cents < 0:
        raise ValueError("limit_cents must be non-negative")
    with vault.write() as conn:
        repos = Repos(conn)
        repos.upsert_budget(category_id, limit_cents, period_kind=period_kind)
        vault.append_audit(
            conn,
            "budget_upsert",
            subject_id=category_id,
            payload={"limit_cents": limit_cents, "period_kind": period_kind},
        )


def get_budgets_report(
    vault: Vault,
    *,
    period: str = "30d",
) -> list[dict[str, object]]:
    """Compute exact integer-cent budget utilization against dashboard cash-flow spend."""
    with vault.read() as conn:
        repos = Repos(conn)
        budgets = repos.list_budgets()
        categories = repos.list_categories(active_only=False)

    if not budgets:
        return []

    dashboard = compute_dashboard_insights(vault, period=period)
    spend_by_category = {cat.category_id: cat.net_spend_cents for cat in dashboard.by_category}
    category_names = {cat.category_id: cat.name for cat in categories}
    progress_rows = compute_budget_progress(
        budgets=[(b.category_id, b.limit_cents) for b in budgets],
        spend_by_category=spend_by_category,
    )

    report: list[dict[str, object]] = []
    for budget, prog in zip(budgets, progress_rows, strict=True):
        report.append(
            {
                "category_id": prog.category_id,
                "category_name": category_names.get(prog.category_id, prog.category_id),
                "period_kind": budget.period_kind,
                "limit_cents": prog.limit_cents,
                "spent_cents": prog.spent_cents,
                "remaining_cents": prog.remaining_cents,
                "pct_used": prog.pct_used,
                "status": prog.status,
            }
        )
    return report


def _answer_safe_to_spend(vault: Vault) -> GroundedAnswer:
    dash = compute_dashboard_insights(vault)
    answer = (
        f"As of {dash.as_of}, your Safe-to-Spend is {_format_usd(dash.safe_to_spend_cents)} "
        f"(liquid balance {_format_usd(dash.liquid_balance_cents)} minus "
        f"{_format_usd(dash.upcoming_bills_cents)} in upcoming bills)."
    )
    facts = (
        f"as_of={dash.as_of}",
        f"safe_to_spend_cents={dash.safe_to_spend_cents}",
        f"liquid_balance_cents={dash.liquid_balance_cents}",
        f"upcoming_bills_cents={dash.upcoming_bills_cents}",
    )
    return GroundedAnswer(answer=answer, facts_used=facts, offline=True)


def _answer_net_worth(vault: Vault) -> GroundedAnswer:
    nw = compute_net_worth(vault)
    answer = (
        f"As of {nw.as_of}, your net worth is {_format_usd(nw.net_worth_cents)} "
        f"across {len(nw.accounts)} account(s): total assets "
        f"{_format_usd(nw.total_assets_cents)} minus total liabilities "
        f"{_format_usd(nw.total_liabilities_cents)}."
    )
    facts = (
        f"as_of={nw.as_of}",
        f"net_worth_cents={nw.net_worth_cents}",
        f"total_assets_cents={nw.total_assets_cents}",
        f"total_liabilities_cents={nw.total_liabilities_cents}",
        f"account_count={len(nw.accounts)}",
    )
    return GroundedAnswer(answer=answer, facts_used=facts, offline=True)


def _answer_subscriptions(vault: Vault) -> GroundedAnswer:
    audit = compute_subscriptions_audit(vault)
    if not audit.items:
        return GroundedAnswer(
            answer="No recurring bills or subscriptions were detected in your vault.",
            facts_used=("subscription_count=0", "total_monthly_cents=0"),
            offline=True,
        )
    top_parts = [
        f"{item.merchant} ({_format_usd(item.monthly_equivalent_cents)}/mo)"
        for item in audit.items[:_TOP_SUBSCRIPTIONS_LIMIT]
    ]
    hike_note = (
        f" {audit.price_hike_count} price hike(s) detected."
        if audit.price_hike_count > 0
        else " No price hikes detected."
    )
    answer = (
        f"Detected {len(audit.items)} subscription/recurring item(s) totaling "
        f"{_format_usd(audit.total_monthly_cents)}/month "
        f"({_format_usd(audit.total_annual_cents)}/year). "
        f"Top items: {', '.join(top_parts)}.{hike_note}"
    )
    facts = (
        f"subscription_count={len(audit.items)}",
        f"total_monthly_cents={audit.total_monthly_cents}",
        f"total_annual_cents={audit.total_annual_cents}",
        f"price_hike_count={audit.price_hike_count}",
    )
    return GroundedAnswer(answer=answer, facts_used=facts, offline=True)


def _answer_emergency_fund(vault: Vault) -> GroundedAnswer:
    health = compute_financial_health(vault)
    answer = (
        f"Your liquid balance is {_format_usd(health.liquid_balance_cents)}, covering "
        f"{health.emergency_runway_months} month(s) of essential needs "
        f"({_format_usd(health.needs_cents)}/period)."
    )
    facts = (
        f"liquid_balance_cents={health.liquid_balance_cents}",
        f"needs_cents={health.needs_cents}",
        f"emergency_runway_months={health.emergency_runway_months}",
    )
    return GroundedAnswer(answer=answer, facts_used=facts, offline=True)


def _answer_savings_and_ratio(vault: Vault) -> GroundedAnswer:
    health = compute_financial_health(vault)
    answer = (
        f"Your 50/30/20 breakdown is {health.needs_pct}% needs "
        f"({_format_usd(health.needs_cents)}), {health.wants_pct}% wants "
        f"({_format_usd(health.wants_cents)}), and {health.savings_pct}% savings "
        f"({_format_usd(health.savings_cents)}) on {_format_usd(health.income_cents)} income "
        f"(health score: {health.health_score}/100)."
    )
    facts = (
        f"income_cents={health.income_cents}",
        f"needs_pct={health.needs_pct}",
        f"wants_pct={health.wants_pct}",
        f"savings_pct={health.savings_pct}",
        f"savings_cents={health.savings_cents}",
        f"health_score={health.health_score}",
    )
    return GroundedAnswer(answer=answer, facts_used=facts, offline=True)


def _answer_fees_and_interest(vault: Vault) -> GroundedAnswer:
    health = compute_financial_health(vault)
    answer = (
        f"You paid {_format_usd(health.fees_interest_cents)} in fees and interest "
        f"in the latest period (as of {health.as_of})."
    )
    facts = (
        f"as_of={health.as_of}",
        f"fees_interest_cents={health.fees_interest_cents}",
    )
    return GroundedAnswer(answer=answer, facts_used=facts, offline=True)


def _answer_income(vault: Vault) -> GroundedAnswer:
    dash = compute_dashboard_insights(vault)
    answer = (
        f"Your recorded income for the current 30-day window (as of {dash.as_of}) is "
        f"{_format_usd(dash.income_cents)}."
    )
    facts = (
        f"as_of={dash.as_of}",
        f"income_cents={dash.income_cents}",
    )
    return GroundedAnswer(answer=answer, facts_used=facts, offline=True)


def _answer_spend_and_categories(vault: Vault) -> GroundedAnswer:
    dash = compute_dashboard_insights(vault)
    with vault.read() as conn:
        categories = Repos(conn).list_categories(active_only=False)
    cat_names = {c.category_id: c.name for c in categories}
    ordered = sorted(
        (c for c in dash.by_category if c.net_spend_cents > 0),
        key=lambda c: (-c.net_spend_cents, c.category_id),
    )
    top = ordered[:_TOP_CATEGORIES_LIMIT]
    if top:
        top_text = ", ".join(
            f"{cat_names.get(c.category_id, c.category_id)} ({_format_usd(c.net_spend_cents)})"
            for c in top
        )
        answer = (
            f"Your net spend (as of {dash.as_of}) is {_format_usd(dash.net_spend_cents)}. "
            f"Top categories: {top_text}."
        )
    else:
        answer = f"Your net spend (as of {dash.as_of}) is {_format_usd(dash.net_spend_cents)}."
    facts = (
        f"as_of={dash.as_of}",
        f"net_spend_cents={dash.net_spend_cents}",
        *(f"category:{c.category_id}={c.net_spend_cents}" for c in top),
    )
    return GroundedAnswer(answer=answer, facts_used=facts, offline=True)


def _answer_overview(vault: Vault) -> GroundedAnswer:
    dash = compute_dashboard_insights(vault)
    nw = compute_net_worth(vault)
    health = compute_financial_health(vault)
    answer = (
        f"Snapshot as of {dash.as_of}: Safe-to-Spend {_format_usd(dash.safe_to_spend_cents)}, "
        f"net worth {_format_usd(nw.net_worth_cents)}, income {_format_usd(dash.income_cents)}, "
        f"net spend {_format_usd(dash.net_spend_cents)}, savings rate {health.savings_pct}%, "
        f"health score {health.health_score}/100."
    )
    facts = (
        f"as_of={dash.as_of}",
        f"safe_to_spend_cents={dash.safe_to_spend_cents}",
        f"net_worth_cents={nw.net_worth_cents}",
        f"income_cents={dash.income_cents}",
        f"net_spend_cents={dash.net_spend_cents}",
        f"savings_pct={health.savings_pct}",
        f"health_score={health.health_score}",
    )
    return GroundedAnswer(answer=answer, facts_used=facts, offline=True)


_COUNT_RE_PATTERN = r"\b(?:last|recent|latest|top|biggest|largest|past|first)\s+(\d{1,2})\b"
_DEFAULT_RECENT_COUNT = 5
_MAX_RECENT_COUNT = 20
_MIN_MATCH_LEN = 3
_STOPWORDS = frozenset(
    {
        "what",
        "were",
        "was",
        "are",
        "is",
        "my",
        "the",
        "for",
        "how",
        "much",
        "did",
        "spend",
        "spent",
        "spending",
        "pay",
        "paid",
        "transactions",
        "transaction",
        "purchases",
        "purchase",
        "charges",
        "charge",
        "expenses",
        "expense",
        "last",
        "recent",
        "latest",
        "show",
        "list",
        "give",
        "tell",
        "about",
        "this",
        "that",
        "from",
        "with",
        "have",
        "been",
        "total",
        "all",
        "any",
        "month",
        "year",
    }
)


def _extract_requested_count(question: str, default: int = _DEFAULT_RECENT_COUNT) -> int:
    match = re.search(_COUNT_RE_PATTERN, question.lower())
    if not match:
        return default
    return max(1, min(_MAX_RECENT_COUNT, int(match.group(1))))


def _format_tx_line(tx: TransactionView) -> str:
    if tx.direction == "transfer":
        amt = f"↔ {_format_usd(abs(tx.user_amount_cents))}"
    elif tx.user_amount_cents > 0:
        amt = f"+{_format_usd(tx.user_amount_cents)}"
    else:
        amt = _format_usd(tx.user_amount_cents)
    return (
        f"{tx.tx_date} · {tx.normalized_merchant} · {amt} ({tx.category_name}, {tx.account_label})"
    )


def _answer_recent_transactions(vault: Vault, question: str) -> GroundedAnswer:
    count = _extract_requested_count(question)
    page = query_transactions(vault, limit=count, offset=0)
    if not page.items:
        return GroundedAnswer(
            answer="No transactions are recorded in your vault yet.",
            facts_used=("transaction_count=0",),
            offline=True,
        )
    lines = [_format_tx_line(tx) for tx in page.items]
    answer = f"Your last {len(page.items)} transaction(s):\n" + "\n".join(
        f"• {line}" for line in lines
    )
    facts = (f"Showing {len(page.items)} of {page.total_count} transactions", *lines)
    return GroundedAnswer(answer=answer, facts_used=facts, offline=True)


def _answer_largest_expenses(vault: Vault, question: str) -> GroundedAnswer:
    count = _extract_requested_count(question)
    page = query_transactions(vault, direction="outflow", limit=500, offset=0)
    expenses = [tx for tx in page.items if tx.category_id != "internal_transfer"]
    expenses.sort(key=lambda tx: (-abs(tx.user_amount_cents), tx.tx_date), reverse=False)
    top = expenses[:count]
    if not top:
        return GroundedAnswer(
            answer="No outflow expenses are recorded in your vault yet.",
            facts_used=("expense_count=0",),
            offline=True,
        )
    lines = [_format_tx_line(tx) for tx in top]
    answer = f"Your top {len(top)} largest expense(s):\n" + "\n".join(f"• {line}" for line in lines)
    facts = (f"Top {len(top)} of {len(expenses)} recorded expenses", *lines)
    return GroundedAnswer(answer=answer, facts_used=facts, offline=True)


def _answer_accounts(vault: Vault) -> GroundedAnswer:
    nw = compute_net_worth(vault)
    if not nw.accounts:
        return GroundedAnswer(
            answer="No active accounts are recorded in your vault yet.",
            facts_used=("account_count=0",),
            offline=True,
        )
    lines = [
        f"{acct.display_label} ({acct.account_type}): {_format_usd(acct.balance_cents)}"
        for acct in nw.accounts
    ]
    answer = (
        f"Active accounts as of {nw.as_of} (net worth {_format_usd(nw.net_worth_cents)}):\n"
        + "\n".join(f"• {line}" for line in lines)
    )
    facts = (f"Net worth: {_format_usd(nw.net_worth_cents)}", *lines)
    return GroundedAnswer(answer=answer, facts_used=facts, offline=True)


def _find_matching_transactions(vault: Vault, question: str) -> tuple[str, list[TransactionView]]:
    q_lower = question.lower()
    page = query_transactions(vault, limit=500, offset=0)
    if not page.items:
        return "", []

    # 1. Exact merchant or category substring match present in the question
    merchants = sorted(
        {
            tx.normalized_merchant
            for tx in page.items
            if len(tx.normalized_merchant) >= _MIN_MATCH_LEN
        },
        key=len,
        reverse=True,
    )
    for merch in merchants:
        if merch.lower() in q_lower:
            matched = [tx for tx in page.items if tx.normalized_merchant.lower() == merch.lower()]
            return merch, matched

    categories = sorted(
        {tx.category_name for tx in page.items if len(tx.category_name) >= _MIN_MATCH_LEN},
        key=len,
        reverse=True,
    )
    for cat in categories:
        if cat.lower() in q_lower:
            matched = [tx for tx in page.items if tx.category_name.lower() == cat.lower()]
            return cat, matched

    # 2. Significant token fallback (>= 4 chars, not a stopword)
    tokens = [tok for tok in re.findall(r"[a-z0-9]{4,}", q_lower) if tok not in _STOPWORDS]
    for tok in tokens:
        matched = [
            tx
            for tx in page.items
            if tok in tx.normalized_merchant.lower()
            or tok in tx.raw_description.lower()
            or tok in tx.category_name.lower()
        ]
        if matched:
            return tok, matched
    return "", []


def _answer_merchant_or_category(
    vault: Vault, label: str, matched: list[TransactionView]
) -> GroundedAnswer:
    outflow_cents = sum(abs(tx.user_amount_cents) for tx in matched if tx.user_amount_cents < 0)
    inflow_cents = sum(tx.user_amount_cents for tx in matched if tx.user_amount_cents > 0)
    net_cents = sum(tx.user_amount_cents for tx in matched)
    recent_lines = [_format_tx_line(tx) for tx in matched[:5]]
    summary_parts = [f"Found {len(matched)} transaction(s) matching '{label}'"]
    if outflow_cents > 0:
        summary_parts.append(f"total spent {_format_usd(outflow_cents)}")
    if inflow_cents > 0:
        summary_parts.append(f"total inflow {_format_usd(inflow_cents)}")
    if outflow_cents == 0 and inflow_cents == 0:
        summary_parts.append(f"net {_format_usd(net_cents)}")
    answer = ", ".join(summary_parts) + ":\n" + "\n".join(f"• {line}" for line in recent_lines)
    facts = (
        f"Matching '{label}': {len(matched)} item(s), spent {_format_usd(outflow_cents)}, net {_format_usd(net_cents)}",
        *recent_lines,
    )
    return GroundedAnswer(answer=answer, facts_used=facts, offline=True)


_INTENT_ROUTES: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        (
            "last ",
            "recent ",
            "latest ",
            "recent transaction",
            "last transaction",
            "latest transaction",
            "recent purchase",
            "recent charge",
        ),
        "recent_transactions",
    ),
    (
        ("biggest", "largest", "highest", "most expensive", "top expense", "top purchase"),
        "largest_expenses",
    ),
    (("safe to spend", "safe-to-spend", "sts", "can i spend"), "safe_to_spend"),
    (("subscription", "recurring", "ai tool", "streaming", "price hike"), "subscriptions"),
    (("emergency", "runway", "rainy day"), "emergency_fund"),
    (("50/30/20", "50-30-20", "savings rate", "saving", "health score"), "savings"),
    (("fee", "interest"), "fees"),
    (("account balance", "accounts", "my accounts", "balances"), "accounts"),
    (("net worth", "asset", "liabilit", "debt"), "net_worth"),
    (("income", "paycheck", "salary", "earn"), "income"),
    (("spend", "spending", "top categor", "expense", "category", "categories"), "spend"),
)


def answer_local_question(vault: Vault, question: str) -> GroundedAnswer:
    """Answer a personal-finance question 100% offline using exact vault ledger figures."""
    q = question.strip().lower()

    # Check explicit transaction-list / largest-expense intents first
    if any(kw in q for kw in _INTENT_ROUTES[0][0]) and any(
        w in q for w in ("transaction", "purchase", "charge", "activity", "payment", "entry")
    ):
        return _answer_recent_transactions(vault, question)
    if any(kw in q for kw in _INTENT_ROUTES[1][0]):
        return _answer_largest_expenses(vault, question)

    # Check dedicated macro intents before merchant/category search
    handlers = {
        "safe_to_spend": _answer_safe_to_spend,
        "subscriptions": _answer_subscriptions,
        "emergency_fund": _answer_emergency_fund,
        "savings": _answer_savings_and_ratio,
        "fees": _answer_fees_and_interest,
        "accounts": _answer_accounts,
        "net_worth": _answer_net_worth,
        "income": _answer_income,
        "spend": _answer_spend_and_categories,
        "overview": _answer_overview,
    }
    for keywords, intent in _INTENT_ROUTES[2:]:
        if intent == "spend":
            continue
        if any(kw in q for kw in keywords):
            return handlers[intent](vault)

    # Check if the user asked about a specific merchant or category name in their ledger
    label, matched = _find_matching_transactions(vault, question)
    if matched:
        return _answer_merchant_or_category(vault, label, matched)

    if any(kw in q for kw in _INTENT_ROUTES[-1][0]):
        return _answer_spend_and_categories(vault)

    return _answer_overview(vault)
