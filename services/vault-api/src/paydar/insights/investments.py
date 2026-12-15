"""Each investment account's latest holdings, from the newest statement that has them."""

from __future__ import annotations

from dataclasses import dataclass

from paydar.store.people import excluded_account_ids
from paydar.store.repos import HoldingRow, Repos
from paydar.store.vault import Vault


@dataclass(frozen=True, slots=True)
class InvestmentAccount:
    account_id: str
    label: str
    account_type: str
    as_of: str
    value_cents: int
    recon_status: str
    holdings: tuple[HoldingRow, ...]


def latest_investments(vault: Vault) -> list[InvestmentAccount]:
    """One entry per active account with holdings, largest value first."""
    with vault.read() as conn:
        repos = Repos(conn)
        excluded = excluded_account_ids(repos)
        accounts = {
            a.account_id: a
            for a in repos.list_accounts(active_only=True)
            if a.account_id not in excluded
        }
        statements = {s.statement_id: s for s in repos.list_statements()}
        holdings = repos.list_holdings()

    by_statement: dict[str, list[HoldingRow]] = {}
    for h in holdings:
        by_statement.setdefault(h.statement_id, []).append(h)
    newest: dict[str, str] = {}
    for statement_id, rows in by_statement.items():
        account_id = rows[0].account_id
        stmt = statements[statement_id]
        current = newest.get(account_id)
        if current is None or stmt.period_end > statements[current].period_end:
            newest[account_id] = statement_id

    out = []
    for account_id, statement_id in newest.items():
        acct = accounts.get(account_id)
        if acct is None:
            continue
        rows = sorted(by_statement[statement_id], key=lambda h: -h.market_value_cents)
        stmt = statements[statement_id]
        out.append(
            InvestmentAccount(
                account_id=account_id,
                label=acct.display_label,
                account_type=acct.account_type,
                as_of=stmt.period_end,
                value_cents=sum(h.market_value_cents for h in rows),
                recon_status=stmt.recon_status,
                holdings=tuple(rows),
            )
        )
    return sorted(out, key=lambda a: -a.value_cents)
