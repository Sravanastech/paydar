"""Fill the SaveTrack template: one balance per kind of account per month, as of the 28th.

Each row is the sum of the owner's accounts of that kind on the 28th of the month, worked
out exactly from the statement covering that day. A month no statement covers stays empty.
Debts are amounts owed (positive). The filled copy is saved next to the template with the
date in its name, readable only by the owner; the template itself is never changed.
"""

from __future__ import annotations

import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from paydar_contracts.parse import INVESTMENT_ACCOUNT_TYPES

from paydar.ledger.day_balance import Period, balance_on, value_in_month
from paydar.ops.month_grid import GridError, fill_grid, read_grid
from paydar.store.people import excluded_account_ids
from paydar.store.repos import AccountRow, Repos
from paydar.store.vault import Vault

DAY = 28
TEMPLATE_SETTING = "savetrack_template"
LOAN_ROW = "Loan"
IRA_ROW = "IRA"
DEBT_SECTION = "EXPENSE ACCOUNTS"
ASSET_SECTION = "INCOME ACCOUNTS"
_WORKPLACE = re.compile(
    r"\b(401\s*\(?k\)?|403\s*\(?b\)?|457|tsp|netbenefits|workplace)", re.IGNORECASE
)

_CAR = re.compile(
    r"\b(auto|car|vehicle|motors?|hyundai|toyota|honda|ford|kia|tesla|nissan|chevrolet|chevy|"
    r"gm financial|bmw|lexus|subaru|mazda|volkswagen|vw|audi|mercedes|jeep|acura|infiniti|volvo)\b",
    re.IGNORECASE,
)
_ROW_BY_TYPE = {
    "checking": "Checking",
    "savings": "Savings",
    "cash": "Savings",
    "brokerage_cash": "Brokerage",
    "brokerage": "Brokerage",
    "credit_card": "Credit card",
    "mortgage": LOAN_ROW,
}


@dataclass(frozen=True, slots=True)
class SaveTrackResult:
    """What was written: counts only, so it is safe to print or share."""

    path: Path
    accounts_by_row: dict[str, int]
    accounts_not_placed: int
    months_filled: int
    values_from_failed_math: int
    rows_missing_in_template: list[str] = field(default_factory=list)


def row_for(account: AccountRow) -> str | None:
    """The template row an account adds into, or None when no row fits it."""
    if account.account_type == "retirement":
        named = f"{account.display_label} {account.institution_key}".replace("_", " ")
        return "401k" if _WORKPLACE.search(named) else IRA_ROW
    if account.account_type == "loan":
        named = f"{account.display_label} {account.institution_key}".replace("_", " ")
        return "Car loan" if _CAR.search(named) else LOAN_ROW
    return _ROW_BY_TYPE.get(account.account_type)


def _dated_path(folder: Path, today: date) -> tuple[Path, int]:
    folder.mkdir(parents=True, exist_ok=True)
    for n in range(1, 1000):
        suffix = "" if n == 1 else f"-{n}"
        path = folder / f"savetrack-{today.isoformat()}{suffix}.xlsx"
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        return path, fd
    msg = "too many SaveTrack files for one day"
    raise FileExistsError(msg)


def build_savetrack(
    vault: Vault, template: Path, *, out_dir: Path | None = None, today: date | None = None
) -> SaveTrackResult:
    """Fill a dated copy of ``template`` from the vault and return what went in."""
    data = template.read_bytes()
    grid = read_grid(data)
    days = [month.replace(day=DAY) for month in grid.months.values()]

    with vault.read() as conn:
        repos = Repos(conn)
        excluded = excluded_account_ids(repos)
        accounts = [
            a for a in repos.list_accounts(active_only=True) if a.account_id not in excluded
        ]
        statements = repos.list_statements()
        transactions = repos.list_transactions()

    periods: dict[str, list[Period]] = defaultdict(list)
    for s in statements:
        periods[s.account_id].append(
            Period(
                s.period_start, s.period_end, s.closing_balance_cents, s.recon_status != "mismatch"
            )
        )
    posted: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for t in transactions:
        if t.status == "posted":
            posted[t.account_id].append((t.post_date, t.amount_cents))

    values: dict[str, dict[date, int]] = defaultdict(dict)
    placed: Counter[str] = Counter()
    not_placed = 0
    from_failed_math = 0
    for account in accounts:
        row = row_for(account)
        if row is None:
            not_placed += 1
            continue
        placed[row] += 1
        mine = periods.get(account.account_id, [])
        for day in days:
            if account.account_type in INVESTMENT_ACCOUNT_TYPES:
                cents = value_in_month(day, mine)
            else:
                cents = balance_on(day, mine, posted.get(account.account_id, []))
            if cents is None:
                continue
            values[row][day] = values[row].get(day, 0) + cents
            covering = [p for p in mine if p.period_start <= day.isoformat() <= p.period_end]
            if covering and not any(p.trusted for p in covering if p.closing_cents is not None):
                from_failed_math += 1

    add_rows = {LOAN_ROW: DEBT_SECTION}
    if placed[IRA_ROW]:
        add_rows[IRA_ROW] = ASSET_SECTION
    filled = fill_grid(data, dict(values), add_rows=add_rows)
    path, fd = _dated_path(out_dir or template.parent, today or date.today())
    with os.fdopen(fd, "wb") as handle:
        handle.write(filled)

    known = set(read_grid(filled).rows)
    return SaveTrackResult(
        path=path,
        accounts_by_row=dict(sorted(placed.items())),
        accounts_not_placed=not_placed,
        months_filled=len({d for months in values.values() for d in months}),
        values_from_failed_math=from_failed_math,
        rows_missing_in_template=sorted(r for r in placed if r.lower() not in known),
    )


def remembered_template(vault: Vault) -> Path | None:
    """The template path saved by the last export, if any."""
    with vault.read() as conn:
        value = Repos(conn).get_setting(TEMPLATE_SETTING)
    return Path(value) if value else None


def remember_template(vault: Vault, template: Path) -> Path:
    """Check ``template`` can be filled, then remember its absolute path in the vault."""
    path = template.expanduser().resolve()
    if path.suffix.lower() != ".xlsx" or not path.is_file():
        msg = "template must be an existing .xlsx file"
        raise GridError(msg)
    read_grid(path.read_bytes())
    with vault.write() as conn:
        Repos(conn).set_setting(TEMPLATE_SETTING, str(path))
    return path
