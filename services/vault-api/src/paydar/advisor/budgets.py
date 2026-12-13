"""Monthly budgets (category rollover + zero-based mode) and transaction splits, in int cents."""

from __future__ import annotations

import calendar
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

from paydar.insights.safe_to_spend import (
    _build_effective_lines,
    compute_budget_progress,
    split_lines_by_tx,
)
from paydar.ledger.cashflow import summarise
from paydar.ledger.splits import validate_splits
from paydar.store.people import excluded_account_ids
from paydar.store.repos import NewTransactionSplit, Repos, TransactionSplitRow
from paydar.store.vault import Vault

BudgetMode = Literal["category", "zero_based"]
BUDGET_MODES: tuple[BudgetMode, ...] = ("category", "zero_based")
DEFAULT_BUDGET_MODE: BudgetMode = "category"
_MODE_KEY = "budget_mode"
_PERIOD_MONTH = "month"
_MONTHS_PER_YEAR = 12
_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")


@dataclass(frozen=True, slots=True)
class BudgetCategoryMonth:
    """One category's budget for a calendar month: available = assigned + carry - spent."""

    category_id: str
    category_name: str
    rollover: bool
    assigned_cents: int
    carry_cents: int
    spent_cents: int
    available_cents: int
    status: str


@dataclass(frozen=True, slots=True)
class BudgetMonthView:
    """Monthly budget view; ready_to_assign_cents is set only in zero-based mode."""

    month: str
    mode: BudgetMode
    income_cents: int
    assigned_total_cents: int
    ready_to_assign_cents: int | None
    categories: tuple[BudgetCategoryMonth, ...]


def parse_month(month: str) -> tuple[int, int]:
    """Parse a calendar month 'YYYY-MM' into (year, month) or raise ValueError."""
    match = _MONTH_RE.match(month)
    if match is None:
        msg = f"month must be YYYY-MM, got {month!r}"
        raise ValueError(msg)
    return int(match.group(1)), int(match.group(2))


def _month_key(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}"


def _months_between(first: str, last: str) -> list[str]:
    year, month = parse_month(first)
    end_year, end_month = parse_month(last)
    out: list[str] = []
    while (year, month) <= (end_year, end_month):
        out.append(_month_key(year, month))
        month += 1
        if month > _MONTHS_PER_YEAR:
            year, month = year + 1, 1
    return out


def _month_bounds(month: str) -> tuple[date, date]:
    year, mon = parse_month(month)
    return date(year, mon, 1), date(year, mon, calendar.monthrange(year, mon)[1])


# -- mode ------------------------------------------------------------------


def _read_mode(repos: Repos) -> BudgetMode:
    stored = repos.get_setting(_MODE_KEY)
    if stored in BUDGET_MODES:
        return stored
    return DEFAULT_BUDGET_MODE


def get_budget_mode(vault: Vault) -> BudgetMode:
    """Return the budget mode setting ('category' when unset)."""
    with vault.read() as conn:
        return _read_mode(Repos(conn))


def set_budget_mode(vault: Vault, mode: str) -> BudgetMode:
    """Switch budget mode; assignments and rollover flags are untouched by design."""
    if mode not in BUDGET_MODES:
        msg = f"budget mode must be one of {BUDGET_MODES}, got {mode!r}"
        raise ValueError(msg)
    with vault.write() as conn:
        Repos(conn).set_setting(_MODE_KEY, mode)
        vault.append_audit(conn, "budget_mode_set", payload={"mode": mode})
    return mode


# -- assignments & rollover ---------------------------------------------------


def _require_category(repos: Repos, category_id: str) -> None:
    if repos.get_category(category_id) is None:
        msg = f"Category not found: {category_id}"
        raise KeyError(msg)


def assign_budget_month(vault: Vault, category_id: str, month: str, assigned_cents: int) -> int:
    """Set the amount assigned to a category for one calendar month."""
    parse_month(month)
    if assigned_cents < 0:
        raise ValueError("assigned_cents must be non-negative")
    with vault.write() as conn:
        repos = Repos(conn)
        _require_category(repos, category_id)
        saved = repos.upsert_budget_month(category_id, month, assigned_cents)
        vault.append_audit(
            conn,
            "budget_month_assigned",
            subject_id=category_id,
            payload={"month": month, "assigned_cents": assigned_cents},
        )
    return saved.assigned_cents


def set_budget_rollover(
    vault: Vault, category_id: str, *, rollover: bool, today: date | None = None
) -> bool:
    """Turn rollover on/off for a category's monthly budget (LookupError if it has none).

    Turning it on records ``today``'s month as the start; carry never accrues before it.
    """
    flag = 1 if rollover else 0
    start_month = _month_key(*((today or date.today()).timetuple()[:2]))
    with vault.write() as conn:
        _require_category(Repos(conn), category_id)
        cursor = conn.execute(
            "UPDATE category_budgets SET rollover = ?, rollover_start_month = CASE"
            " WHEN ? = 0 OR (rollover = 1 AND rollover_start_month IS NOT NULL)"
            " THEN rollover_start_month ELSE ? END"
            " WHERE category_id = ? AND period_kind = ?",
            (flag, flag, start_month, category_id, _PERIOD_MONTH),
        )
        if cursor.rowcount == 0:
            msg = f"No monthly budget for {category_id}; set a monthly limit first"
            raise LookupError(msg)
        vault.append_audit(
            conn, "budget_rollover_set", subject_id=category_id, payload={"rollover": rollover}
        )
    return rollover


# -- splits ---------------------------------------------------------------------


def get_transaction_splits(vault: Vault, tx_id: str) -> list[TransactionSplitRow]:
    """Return a transaction's splits (empty when it is not split)."""
    with vault.read() as conn:
        repos = Repos(conn)
        if repos.get_transaction(tx_id) is None:
            msg = f"Transaction not found: {tx_id}"
            raise KeyError(msg)
        return repos.list_transaction_splits(tx_id)


def set_transaction_splits(
    vault: Vault, tx_id: str, splits: Sequence[NewTransactionSplit]
) -> list[TransactionSplitRow]:
    """Replace a transaction's splits; an empty list clears them. Raises SplitError if invalid."""
    with vault.write() as conn:
        repos = Repos(conn)
        tx = repos.get_transaction(tx_id)
        if tx is None:
            msg = f"Transaction not found: {tx_id}"
            raise KeyError(msg)
        if splits:
            validate_splits(tx.amount_cents, [s.amount_cents for s in splits])
            for split in splits:
                category = repos.get_category(split.category_id)
                if category is None or category.is_container:
                    msg = f"Unknown or container category: {split.category_id}"
                    raise ValueError(msg)
        saved = repos.replace_transaction_splits(tx_id, splits)
        vault.append_audit(
            conn,
            "tx_splits_replaced",
            subject_id=tx_id,
            payload={
                "split_count": len(saved),
                "categories": sorted({s.category_id for s in saved}),
            },
        )
    return saved


# -- month view -------------------------------------------------------------------


def compute_budget_month(vault: Vault, month: str) -> BudgetMonthView:  # noqa: PLR0915
    """Compute per-category assigned/carry/spent/available and zero-based ready-to-assign."""
    parse_month(month)
    with vault.read() as conn:
        repos = Repos(conn)
        mode = _read_mode(repos)
        accounts = {a.account_id: a for a in repos.list_accounts(active_only=False)}
        categories = repos.list_categories(active_only=False)
        excluded = excluded_account_ids(repos)
        statements = [st for st in repos.list_statements() if st.account_id not in excluded]
        transactions = [t for t in repos.list_transactions() if t.account_id not in excluded]
        split_rows = repos.list_all_transaction_splits()
        budget_rows = conn.execute(
            "SELECT category_id, limit_cents, rollover, rollover_start_month"
            " FROM category_budgets WHERE period_kind = ?",
            (_PERIOD_MONTH,),
        ).fetchall()
        month_rows = conn.execute(
            "SELECT category_id, month, assigned_cents FROM budget_months WHERE month <= ?",
            (month,),
        ).fetchall()

    group_by_category = {c.category_id: (c.group_key or "unassigned") for c in categories}
    names = {c.category_id: c.name for c in categories}
    limits = {str(r["category_id"]): int(r["limit_cents"]) for r in budget_rows}
    rollover = {str(r["category_id"]): bool(r["rollover"]) for r in budget_rows}
    assigned_rows = {
        (str(r["category_id"]), str(r["month"])): int(r["assigned_cents"]) for r in month_rows
    }
    splits = split_lines_by_tx(split_rows, group_by_category)
    lines = _build_effective_lines(
        transactions,
        accounts,
        group_by_category,
        {s.statement_id: s.recon_status for s in statements},
    )

    budgeted = sorted(set(limits) | {cat for cat, _ in assigned_rows})
    first_row: dict[str, str] = {}
    for cat, row_month in assigned_rows:
        first_row[cat] = min(first_row.get(cat, row_month), row_month)
    # Carry accrues only from max(rollover start, first assignment row); NULL start = no history.
    carry_start = {
        str(r["category_id"]): max(
            str(r["rollover_start_month"] or month), first_row.get(str(r["category_id"]), "")
        )
        for r in budget_rows
    }
    ready_start = min(first_row.values(), default=month)
    months = _months_between(min([ready_start, month, *carry_start.values()]), month)

    carry = dict.fromkeys(budgeted, 0)
    ready_carry = 0
    ready_cents = 0
    income_cents = 0
    assigned_total = 0
    spent: dict[str, int] = {}
    assigned: dict[str, int] = {}
    current_carry: dict[str, int] = {}
    for current in months:
        start, end = _month_bounds(current)
        flow = summarise(lines, start=start, end=end, splits=splits)
        spent = {c.category_id: c.net_spend_cents for c in flow.by_category}
        assigned = {cat: assigned_rows.get((cat, current), limits.get(cat, 0)) for cat in budgeted}
        assigned_total = sum(assigned.values())
        income_cents = flow.income_cents
        current_carry = dict(carry)
        ready_cents = income_cents + ready_carry - assigned_total
        overspend = 0
        for cat in budgeted:
            available = assigned[cat] + carry[cat] - spent.get(cat, 0)
            rolls = rollover.get(cat, False) and current >= carry_start.get(cat, month)
            carry[cat] = available if rolls else 0
            if not rolls:
                overspend += min(available, 0)
        if current >= ready_start:
            # Non-rollover overspend is not carried by its category, so it comes out of ready.
            ready_carry = ready_cents + overspend

    progress = compute_budget_progress(
        budgets=[(cat, assigned[cat]) for cat in budgeted],
        spend_by_category=spent,
        carry_by_category=current_carry,
    )
    rows = tuple(
        BudgetCategoryMonth(
            category_id=prog.category_id,
            category_name=names.get(prog.category_id, prog.category_id),
            rollover=rollover.get(prog.category_id, False),
            assigned_cents=assigned[prog.category_id],
            carry_cents=current_carry[prog.category_id],
            spent_cents=prog.spent_cents,
            available_cents=prog.remaining_cents,
            status=prog.status,
        )
        for prog in progress
    )
    return BudgetMonthView(
        month=month,
        mode=mode,
        income_cents=income_cents,
        assigned_total_cents=assigned_total,
        ready_to_assign_cents=ready_cents if mode == "zero_based" else None,
        categories=rows,
    )
