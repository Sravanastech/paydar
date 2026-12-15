"""Month-by-month trends: net worth at each month end, and money in and out per month.

Net worth here comes from statements only (manual balances have no history), using the
exact balance on the last day of each month. ``accounts_covered`` says how many accounts
had a statement covering that day, so a month missing a statement is visible, not hidden.
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from paydar_contracts.parse import INVESTMENT_ACCOUNT_TYPES

from paydar.insights.safe_to_spend import compute_dashboard_insights
from paydar.ledger.day_balance import Period, balance_on, value_in_month
from paydar.store.people import excluded_account_ids
from paydar.store.repos import Repos
from paydar.store.vault import Vault

MAX_MONTHS = 36


@dataclass(frozen=True, slots=True)
class NetWorthPoint:
    month: str
    assets_cents: int
    liabilities_cents: int
    net_worth_cents: int
    accounts_covered: int
    accounts_open: int


@dataclass(frozen=True, slots=True)
class CashFlowPoint:
    month: str
    income_cents: int
    spending_cents: int
    net_cents: int


def _month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def _months(first: date, last: date, limit: int) -> list[date]:
    ends: list[date] = []
    year, month = last.year, last.month
    while len(ends) < limit and (year, month) >= (first.year, first.month):
        ends.append(_month_end(year, month))
        year, month = (year, month - 1) if month > 1 else (year - 1, 12)
    return ends[::-1]


def net_worth_history(vault: Vault, *, months: int = 12) -> list[NetWorthPoint]:
    """Net worth at the end of each month that has statement data, oldest first."""
    with vault.read() as conn:
        repos = Repos(conn)
        excluded = excluded_account_ids(repos)
        accounts = [
            a for a in repos.list_accounts(active_only=True) if a.account_id not in excluded
        ]
        statements = repos.list_statements()
        transactions = repos.list_transactions()
    mine = {a.account_id for a in accounts}
    statements = [s for s in statements if s.account_id in mine]
    if not statements:
        return []

    periods: dict[str, list[Period]] = defaultdict(list)
    first_start: dict[str, str] = {}
    for s in statements:
        periods[s.account_id].append(
            Period(
                s.period_start, s.period_end, s.closing_balance_cents, s.recon_status != "mismatch"
            )
        )
        first_start[s.account_id] = min(
            first_start.get(s.account_id, s.period_start), s.period_start
        )
    posted: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for t in transactions:
        if t.status == "posted" and t.account_id in mine:
            posted[t.account_id].append((t.post_date, t.amount_cents))

    first = date.fromisoformat(min(s.period_start for s in statements))
    last = date.fromisoformat(max(s.period_end for s in statements))
    points = []
    for end in _months(first, last, min(months, MAX_MONTHS)):
        assets = liabilities = covered = open_count = 0
        for acct in accounts:
            if first_start.get(acct.account_id, "9999") > end.isoformat():
                continue
            open_count += 1
            if acct.account_type in INVESTMENT_ACCOUNT_TYPES:
                cents = value_in_month(end, periods[acct.account_id])
            else:
                cents = balance_on(end, periods[acct.account_id], posted[acct.account_id])
            if cents is None:
                continue
            covered += 1
            if acct.account_class == "liability":
                liabilities += cents
            else:
                assets += cents
        points.append(
            NetWorthPoint(
                month=end.strftime("%Y-%m"),
                assets_cents=assets,
                liabilities_cents=liabilities,
                net_worth_cents=assets - liabilities,
                accounts_covered=covered,
                accounts_open=open_count,
            )
        )
    return points


def cash_flow_history(vault: Vault, *, months: int = 12) -> list[CashFlowPoint]:
    """Income, spending and net for each calendar month that has data, oldest first."""
    with vault.read() as conn:
        dates = [t.post_date for t in Repos(conn).list_transactions()]
    if not dates:
        return []
    first, last = date.fromisoformat(min(dates)), date.fromisoformat(max(dates))
    points = []
    for end in _months(first, last, min(months, MAX_MONTHS)):
        report = compute_dashboard_insights(vault, period=end.strftime("%Y-%m"), today=end)
        points.append(
            CashFlowPoint(
                month=end.strftime("%Y-%m"),
                income_cents=report.income_cents,
                spending_cents=report.net_spend_cents,
                net_cents=report.income_cents - report.net_spend_cents,
            )
        )
    return points
