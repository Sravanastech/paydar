"""Goal progress, on-track projection and debt-payoff dates in exact integer cents."""

from __future__ import annotations

import calendar
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from paydar.advisor.planner import DebtInput, compare_debt_strategies
from paydar.insights.safe_to_spend import _latest_statement_by_account
from paydar.store.people import excluded_account_ids
from paydar.store.repos import GoalContributionRow, GoalRow, ManualBalanceRow, Repos
from paydar.store.vault import Vault

_MONTHS_PER_YEAR = 12
_PCT = 100
_DEBT_KIND = "debt_payoff"


@dataclass(frozen=True, slots=True)
class GoalProgress:
    """Progress snapshot for one goal; every amount is integer cents."""

    goal_id: str
    name: str
    kind: str
    target_cents: int
    target_date: str | None
    linked_account_id: str | None
    linked_manual_item_id: str | None
    monthly_contribution_cents: int
    archived: bool
    current_cents: int
    source: str
    months_left: int | None
    projected_cents: int
    pct_complete: int
    on_track: bool
    payoff_date: str | None


def add_months(start: date, months: int) -> date:
    """Return ``start`` shifted by whole calendar months, clamping the day to month end."""
    total = start.year * _MONTHS_PER_YEAR + (start.month - 1) + months
    year, month0 = divmod(total, _MONTHS_PER_YEAR)
    month = month0 + 1
    day = min(start.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def whole_months_between(start: date, end: date) -> int:
    """Count complete calendar months from ``start`` to ``end`` (0 when end is not later)."""
    months = (end.year - start.year) * _MONTHS_PER_YEAR + (end.month - start.month)
    if end.day < start.day:
        months -= 1
    return max(0, months)


def _debt_payoff_date(
    goal: GoalRow,
    remaining_cents: int,
    manual: ManualBalanceRow | None,
    today: date,
) -> date | None:
    """Payoff date for a single debt, using the advisor's avalanche plan schedule."""
    if remaining_cents <= 0:
        return today
    debt = DebtInput(
        name=goal.goal_id,
        balance_cents=remaining_cents,
        apr_bps=manual.apr_bps if manual is not None else 0,
        min_payment_cents=manual.min_payment_cents if manual is not None else 0,
    )
    plan = compare_debt_strategies([debt], extra_monthly_cents=goal.monthly_contribution_cents)
    schedule = plan.avalanche
    if schedule.total_paid_cents - schedule.total_interest_cents < remaining_cents:
        return None  # never paid off within the planner horizon
    return add_months(today, schedule.months_to_payoff)


def compute_goal_progress(
    goal: GoalRow,
    *,
    account_balances: Mapping[str, int],
    manual_items: Mapping[str, ManualBalanceRow],
    contributions: Sequence[GoalContributionRow],
    today: date,
) -> GoalProgress:
    """Compute progress from linked account, else linked manual item, else contributions."""
    manual = manual_items.get(goal.linked_manual_item_id) if goal.linked_manual_item_id else None
    balance: int | None = None
    if goal.linked_account_id and goal.linked_account_id in account_balances:
        balance, source = account_balances[goal.linked_account_id], "account"
    elif manual is not None:
        balance, source = manual.balance_cents, "manual"
    else:
        source = "contributions"

    target_date = date.fromisoformat(goal.target_date) if goal.target_date else None
    months_left = whole_months_between(today, target_date) if target_date else None
    payoff: date | None = None

    if goal.kind == _DEBT_KIND and balance is not None:
        remaining = abs(balance)
        current = max(0, goal.target_cents - remaining)
        payoff = _debt_payoff_date(goal, remaining, manual, today)
        projected = goal.target_cents if payoff is not None else current
        if target_date is not None:
            on_track = payoff is not None and payoff <= target_date
        else:
            on_track = payoff is not None
    else:
        current = balance if balance is not None else sum(c.amount_cents for c in contributions)
        projected = current + goal.monthly_contribution_cents * (months_left or 0)
        on_track = projected >= goal.target_cents if target_date is not None else True

    pct = min(_PCT, max(0, current) * _PCT // goal.target_cents) if goal.target_cents > 0 else 0
    return GoalProgress(
        goal_id=goal.goal_id,
        name=goal.name,
        kind=goal.kind,
        target_cents=goal.target_cents,
        target_date=goal.target_date,
        linked_account_id=goal.linked_account_id,
        linked_manual_item_id=goal.linked_manual_item_id,
        monthly_contribution_cents=goal.monthly_contribution_cents,
        archived=goal.archived,
        current_cents=current,
        source=source,
        months_left=months_left,
        projected_cents=projected,
        pct_complete=pct,
        on_track=on_track,
        payoff_date=payoff.isoformat() if payoff is not None else None,
    )


def list_goal_progress(
    vault: Vault,
    *,
    today: date,
    include_archived: bool = False,
    goal_id: str | None = None,
) -> tuple[GoalProgress, ...]:
    """Load goals and their inputs from the vault and compute progress for each."""
    with vault.read() as conn:
        repos = Repos(conn)
        if goal_id is not None:
            found = repos.get_goal(goal_id)
            goals = [found] if found is not None else []
        else:
            goals = repos.list_goals(include_archived=include_archived)
        excluded = excluded_account_ids(repos)
        statements = [s for s in repos.list_statements() if s.account_id not in excluded]
        manual_items = {m.item_id: m for m in repos.list_manual_balances()}
        contributions = {g.goal_id: repos.list_goal_contributions(g.goal_id) for g in goals}

    account_balances = {
        account_id: stmt.closing_balance_cents
        for account_id, stmt in _latest_statement_by_account(statements).items()
        if stmt.closing_balance_cents is not None
    }
    return tuple(
        compute_goal_progress(
            g,
            account_balances=account_balances,
            manual_items=manual_items,
            contributions=contributions[g.goal_id],
            today=today,
        )
        for g in goals
    )
