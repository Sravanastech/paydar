"""100% offline deterministic financial advisor and Tier-1 zero-PII research templates."""

from __future__ import annotations

import calendar
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Literal

from paydar.insights.safe_to_spend import compute_safe_to_spend, split_lines_by_tx
from paydar.ledger.cashflow import summarise
from paydar.ledger.models import (
    AccountClass,
    Direction,
    EffectiveLine,
    TransferStatus,
    TxStatus,
)
from paydar.ledger.splits import SplitLine
from paydar.store.people import excluded_account_ids
from paydar.store.repos import AccountRow, PayrollProfileRow, Repos, TransactionRow
from paydar.store.vault import Vault

_PCT_SCALE = 100
_MONTHS_PER_YEAR = 12
_SEMIMONTHLY_PER_MONTH = 2
_BIWEEKLY_PER_YEAR = 26
_WEEKLY_PER_YEAR = 52
_WANTS_TARGET_PCT = 30
_SAVINGS_TARGET_PCT = 20
_EMERGENCY_MIN_MONTHS = 3
_EMERGENCY_STRONG_MONTHS = 6
_FEE_LOW_CENTS = 2_500
_FEE_MODERATE_CENTS = 10_000

_SAVINGS_SCORE_TIERS: tuple[tuple[int, int], ...] = (
    (20, 35),
    (15, 28),
    (10, 20),
    (5, 12),
    (1, 6),
)

_TOPIC_IRS_LIMITS = (
    "irs_2026_contribution_limits",
    "2026 IRS 401(k), IRA, and HSA Contribution Limits",
    "2026 IRS 401k traditional Roth IRA and HSA annual contribution limits and catch-up rules",
    "Tax-advantaged contribution ceilings update annually and apply broadly to salaried households.",
)
_TOPIC_HYSA_BENCHMARKS = (
    "hysa_apy_benchmarks",
    "High-Yield Savings Account (HYSA) APY Benchmarks",
    "current FDIC insured high yield savings account APY benchmarks and Treasury bill yields",
    "Comparing liquid cash yields against current FDIC-insured benchmarks prevents idle-cash drag.",
)
_TOPIC_DEBT_AVALANCHE = (
    "debt_avalanche_math",
    "Debt Avalanche vs. Debt Snowball Payoff Math",
    "debt avalanche vs debt snowball interest savings math and credit card APR reduction strategies",
    "Prioritizing highest-APR balances minimizes cumulative interest charges over time.",
)
_TOPIC_EMERGENCY_LADDER = (
    "emergency_fund_liquidity",
    "Emergency Fund Sizing & Liquidity Tiers",
    "personal finance emergency fund 3 to 6 months essential expenses HYSA vs short term Treasury bills",
    "Maintaining 3 to 6 months of essential expenses in liquid accounts protects against income shocks.",
)


@dataclass(frozen=True, slots=True)
class Recommendation:
    """Deterministic, integer-cent-grounded financial recommendation."""

    code: str
    severity: Literal["info", "warn", "action"]
    title: str
    detail: str
    impact_cents: int | None = None


@dataclass(frozen=True, slots=True)
class ResearchTopic:
    """Tier-1 public research template containing zero personal financial data."""

    topic_id: str
    title: str
    anonymous_query: str
    why_relevant: str


@dataclass(frozen=True, slots=True)
class FinancialHealthReport:
    """Exact integer-cent financial health assessment computed 100% offline."""

    as_of: str
    income_cents: int
    needs_cents: int
    wants_cents: int
    savings_cents: int
    debt_cents: int
    fees_interest_cents: int
    needs_pct: int
    wants_pct: int
    savings_pct: int
    debt_pct: int
    liquid_balance_cents: int
    emergency_runway_months: int
    health_score: int
    recommendations: tuple[Recommendation, ...]
    tier1_research_topics: tuple[ResearchTopic, ...]
    pretax_savings_monthly_cents: int = 0
    true_savings_rate_pct: int | None = None


def _monthly_from_cadence(per_check_cents: int, cadence: str) -> int:
    """Convert a per-paycheck integer-cent amount to monthly integer cents."""
    if cadence == "monthly":
        return per_check_cents
    if cadence == "semimonthly":
        return per_check_cents * _SEMIMONTHLY_PER_MONTH
    if cadence == "biweekly":
        return (per_check_cents * _BIWEEKLY_PER_YEAR) // _MONTHS_PER_YEAR
    if cadence == "weekly":
        return (per_check_cents * _WEEKLY_PER_YEAR) // _MONTHS_PER_YEAR
    raise ValueError(f"unsupported payroll cadence: {cadence!r}")


def monthly_pretax_savings_cents(profile: PayrollProfileRow) -> int:
    """Compute exact integer-cent monthly pre-tax 401(k) + HSA savings from payroll profile."""
    per_check = profile.pre_tax_401k_cents + profile.pre_tax_hsa_cents
    return _monthly_from_cadence(per_check, profile.cadence)


def monthly_gross_cents(profile: PayrollProfileRow) -> int:
    """Compute exact integer-cent monthly gross pay from payroll profile."""
    return _monthly_from_cadence(profile.gross_pay_cents, profile.cadence)


def _int_pct(part_cents: int, total_cents: int) -> int:
    """Compute integer percentage truncated toward zero without floating-point math."""
    if total_cents <= 0:
        return 0
    if part_cents < 0:
        return -((abs(part_cents) * _PCT_SCALE) // total_cents)
    return (part_cents * _PCT_SCALE) // total_cents


def _format_usd(cents: int) -> str:
    """Format exact integer cents as a USD string without floating-point math."""
    sign = "-" if cents < 0 else ""
    mag = abs(cents)
    dollars = mag // 100
    rem = mag % 100
    return f"{sign}${dollars:,}.{rem:02d}"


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


def _compute_health_score(
    *,
    savings_pct: int,
    emergency_runway_months: int,
    fees_interest_cents: int,
    mismatch_count: int,
    review_count: int,
) -> int:
    savings_pts = 0
    for threshold, pts in _SAVINGS_SCORE_TIERS:
        if savings_pct >= threshold:
            savings_pts = pts
            break

    if emergency_runway_months >= _EMERGENCY_STRONG_MONTHS:
        runway_pts = 35
    elif emergency_runway_months >= _EMERGENCY_MIN_MONTHS:
        runway_pts = 25
    elif emergency_runway_months >= 1:
        runway_pts = 12
    else:
        runway_pts = 0

    if fees_interest_cents <= 0:
        fee_pts = 15
    elif fees_interest_cents <= _FEE_LOW_CENTS:
        fee_pts = 10
    elif fees_interest_cents <= _FEE_MODERATE_CENTS:
        fee_pts = 5
    else:
        fee_pts = 0

    hygiene_pts = 15
    if mismatch_count > 0:
        hygiene_pts -= 10
    if review_count > 0:
        hygiene_pts -= 5
    hygiene_pts = max(0, hygiene_pts)

    return max(0, min(100, savings_pts + runway_pts + fee_pts + hygiene_pts))


def _build_recommendations(  # noqa: PLR0913
    *,
    income_cents: int,
    needs_cents: int,
    wants_cents: int,
    savings_cents: int,
    fees_interest_cents: int,
    wants_pct: int,
    savings_pct: int,
    liquid_balance_cents: int,
    emergency_runway_months: int,
    review_count: int,
    mismatch_count: int,
) -> tuple[Recommendation, ...]:
    recs: list[Recommendation] = []

    if income_cents > 0 and wants_pct > _WANTS_TARGET_PCT:
        target_wants = (income_cents * _WANTS_TARGET_PCT) // _PCT_SCALE
        excess_cents = max(0, wants_cents - target_wants)
        recs.append(
            Recommendation(
                code="high_wants",
                severity="warn",
                title="Discretionary spending exceeds 30% of income",
                detail=(
                    f"Wants spending is {wants_pct}% of income ({_format_usd(wants_cents)}), "
                    f"which is {_format_usd(excess_cents)} above the 30% benchmark."
                ),
                impact_cents=excess_cents,
            )
        )

    if income_cents > 0 and savings_pct < _SAVINGS_TARGET_PCT:
        target_savings = (income_cents * _SAVINGS_TARGET_PCT) // _PCT_SCALE
        gap_cents = max(0, target_savings - savings_cents)
        recs.append(
            Recommendation(
                code="low_savings",
                severity="action",
                title="Savings rate is below the 20% target",
                detail=(
                    f"Current savings rate is {savings_pct}% ({_format_usd(savings_cents)}). "
                    f"Redirecting {_format_usd(gap_cents)} more per period reaches 20%."
                ),
                impact_cents=gap_cents,
            )
        )

    if needs_cents > 0 and emergency_runway_months < _EMERGENCY_MIN_MONTHS:
        target_reserve = needs_cents * _EMERGENCY_MIN_MONTHS
        shortfall_cents = max(0, target_reserve - liquid_balance_cents)
        recs.append(
            Recommendation(
                code="low_emergency_fund",
                severity="action",
                title="Emergency runway is under 3 months of essential needs",
                detail=(
                    f"Liquid balances cover {emergency_runway_months} month(s) of essential needs. "
                    f"Building {_format_usd(shortfall_cents)} more reaches a 3-month buffer."
                ),
                impact_cents=shortfall_cents,
            )
        )

    if fees_interest_cents > 0:
        recs.append(
            Recommendation(
                code="fee_interest_drag",
                severity="action",
                title="Eliminate avoidable fees and interest charges",
                detail=(
                    f"You paid {_format_usd(fees_interest_cents)} in fees and interest this period. "
                    "Review autopay, account minimums, and high-APR balances to stop fee drag."
                ),
                impact_cents=fees_interest_cents,
            )
        )

    if review_count > 0:
        recs.append(
            Recommendation(
                code="uncategorized_review",
                severity="info",
                title="Review uncategorized or flagged transactions",
                detail=(
                    f"{review_count} transaction(s) are uncategorized or flagged for review. "
                    "Categorizing them improves 50/30/20 and cash-flow accuracy."
                ),
                impact_cents=None,
            )
        )

    if mismatch_count > 0:
        recs.append(
            Recommendation(
                code="statement_mismatch",
                severity="warn",
                title="Resolve statement reconciliation mismatches",
                detail=(
                    f"{mismatch_count} statement(s) have a reconciliation mismatch and are "
                    "excluded from trusted cash-flow totals until resolved."
                ),
                impact_cents=None,
            )
        )

    return tuple(recs)


def _build_research_topics(
    *,
    debt_cents: int,
    fees_interest_cents: int,
    emergency_runway_months: int,
) -> tuple[ResearchTopic, ...]:
    raw_topics = [_TOPIC_IRS_LIMITS, _TOPIC_HYSA_BENCHMARKS]
    if debt_cents > 0 or fees_interest_cents > 0:
        raw_topics.append(_TOPIC_DEBT_AVALANCHE)
    if emergency_runway_months < _EMERGENCY_STRONG_MONTHS:
        raw_topics.append(_TOPIC_EMERGENCY_LADDER)
    return tuple(
        ResearchTopic(
            topic_id=topic_id,
            title=title,
            anonymous_query=query,
            why_relevant=why,
        )
        for topic_id, title, query, why in raw_topics
    )


@dataclass(frozen=True, slots=True)
class _MonthlyTotals:
    income_cents: int
    net_spend_cents: int
    needs_cents: int
    wants_cents: int
    savings_cents: int
    debt_cents: int
    fees_interest_cents: int


def _aggregate_latest_month(
    transactions: Sequence[TransactionRow],
    accounts_by_id: Mapping[str, AccountRow],
    group_by_category: Mapping[str, str],
    recon_by_statement: Mapping[str, str],
    splits: Mapping[str, Sequence[SplitLine]] | None = None,
) -> _MonthlyTotals:
    if not transactions:
        return _MonthlyTotals(0, 0, 0, 0, 0, 0, 0)

    latest_tx_date = max(date.fromisoformat(t.tx_date) for t in transactions)
    last_day = calendar.monthrange(latest_tx_date.year, latest_tx_date.month)[1]
    month_start = date(latest_tx_date.year, latest_tx_date.month, 1)
    month_end = date(latest_tx_date.year, latest_tx_date.month, last_day)
    effective_lines = _build_effective_lines(
        transactions,
        accounts_by_id,
        group_by_category,
        recon_by_statement,
    )
    cashflow = summarise(effective_lines, start=month_start, end=month_end, splits=splits)

    needs_cents = 0
    wants_cents = 0
    debt_cents = 0
    fees_interest_cents = 0
    explicit_savings_cents = 0

    for cat in cashflow.by_category:
        if cat.group_key == "needs":
            needs_cents += cat.net_spend_cents
        elif cat.group_key == "wants":
            wants_cents += cat.net_spend_cents
        elif cat.group_key == "debt":
            debt_cents += cat.net_spend_cents
        elif cat.group_key == "savings":
            explicit_savings_cents += cat.net_spend_cents
        if cat.category_id == "fees_interest":
            fees_interest_cents += cat.net_spend_cents

    savings_cents = (cashflow.income_cents - cashflow.net_spend_cents) + explicit_savings_cents
    return _MonthlyTotals(
        income_cents=cashflow.income_cents,
        net_spend_cents=cashflow.net_spend_cents,
        needs_cents=needs_cents,
        wants_cents=wants_cents,
        savings_cents=savings_cents,
        debt_cents=debt_cents,
        fees_interest_cents=fees_interest_cents,
    )


def compute_financial_health(vault: Vault) -> FinancialHealthReport:
    """Compute a deterministic, integer-cent financial health report from an unlocked vault."""
    with vault.read() as conn:
        repos = Repos(conn)
        excluded = excluded_account_ids(repos)
        accounts = [
            a for a in repos.list_accounts(active_only=True) if a.account_id not in excluded
        ]
        categories = repos.list_categories(active_only=False)
        statements = [s for s in repos.list_statements() if s.account_id not in excluded]
        transactions = [t for t in repos.list_transactions() if t.account_id not in excluded]
        payroll_profile = repos.get_payroll_profile()
        split_rows = repos.list_all_transaction_splits()

    accounts_by_id = {a.account_id: a for a in accounts}
    group_by_category = {c.category_id: (c.group_key or "unassigned") for c in categories}
    recon_by_statement = {s.statement_id: s.recon_status for s in statements}

    if statements:
        as_of_date = max(date.fromisoformat(s.period_end) for s in statements)
    elif transactions:
        as_of_date = max(date.fromisoformat(t.post_date) for t in transactions)
    else:
        as_of_date = datetime.now(UTC).date()

    sts_snapshot = compute_safe_to_spend(
        accounts=accounts,
        statements=statements,
        transactions=transactions,
        as_of=as_of_date,
    )
    liquid_balance_cents = sts_snapshot.liquid_balance_cents

    totals = _aggregate_latest_month(
        transactions,
        accounts_by_id,
        group_by_category,
        recon_by_statement,
        split_lines_by_tx(split_rows, group_by_category),
    )

    needs_pct = _int_pct(totals.needs_cents, totals.income_cents)
    wants_pct = _int_pct(totals.wants_cents, totals.income_cents)
    savings_pct = _int_pct(totals.savings_cents, totals.income_cents)
    debt_pct = _int_pct(totals.debt_cents, totals.income_cents)

    emergency_runway_months = (
        max(0, liquid_balance_cents) // max(totals.needs_cents, 1) if totals.needs_cents > 0 else 0
    )

    review_count = sum(
        1 for tx in transactions if tx.needs_review or tx.category_id == "uncategorized"
    )
    mismatch_count = sum(1 for stmt in statements if stmt.recon_status == "mismatch")

    health_score = _compute_health_score(
        savings_pct=savings_pct,
        emergency_runway_months=emergency_runway_months,
        fees_interest_cents=totals.fees_interest_cents,
        mismatch_count=mismatch_count,
        review_count=review_count,
    )

    recommendations = _build_recommendations(
        income_cents=totals.income_cents,
        needs_cents=totals.needs_cents,
        wants_cents=totals.wants_cents,
        savings_cents=totals.savings_cents,
        fees_interest_cents=totals.fees_interest_cents,
        wants_pct=wants_pct,
        savings_pct=savings_pct,
        liquid_balance_cents=liquid_balance_cents,
        emergency_runway_months=emergency_runway_months,
        review_count=review_count,
        mismatch_count=mismatch_count,
    )

    tier1_research_topics = _build_research_topics(
        debt_cents=totals.debt_cents,
        fees_interest_cents=totals.fees_interest_cents,
        emergency_runway_months=emergency_runway_months,
    )

    pretax_savings_monthly = 0
    true_savings_rate_pct: int | None = None
    if payroll_profile is not None:
        pretax_savings_monthly = monthly_pretax_savings_cents(payroll_profile)
        gross_monthly = monthly_gross_cents(payroll_profile)
        post_tax_savings = max(0, totals.income_cents - totals.net_spend_cents)
        true_savings_rate_pct = ((post_tax_savings + pretax_savings_monthly) * _PCT_SCALE) // max(
            1, gross_monthly
        )

    return FinancialHealthReport(
        as_of=as_of_date.isoformat(),
        income_cents=totals.income_cents,
        needs_cents=totals.needs_cents,
        wants_cents=totals.wants_cents,
        savings_cents=totals.savings_cents,
        debt_cents=totals.debt_cents,
        fees_interest_cents=totals.fees_interest_cents,
        needs_pct=needs_pct,
        wants_pct=wants_pct,
        savings_pct=savings_pct,
        debt_pct=debt_pct,
        liquid_balance_cents=liquid_balance_cents,
        emergency_runway_months=emergency_runway_months,
        health_score=health_score,
        recommendations=recommendations,
        tier1_research_topics=tier1_research_topics,
        pretax_savings_monthly_cents=pretax_savings_monthly,
        true_savings_rate_pct=true_savings_rate_pct,
    )
