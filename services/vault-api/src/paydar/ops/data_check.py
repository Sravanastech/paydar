"""Data Check: is what Paydar shows complete and right? Fixed math only, no AI, read-only.

Per account: rows stored twice, statement math, balance carried from one statement to the
next, months missing, how current it is, and whether it has a balance at all. Across
accounts: two accounts that hold the same history. Totals come from the same net-worth
code Ask Paydar uses, so the check and the app cannot disagree.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date
from itertools import combinations
from typing import Literal

from paydar.advisor.planner import compute_net_worth
from paydar.ingest.copies import (
    Stored,
    copies_left,
    load_all,
    looks_like_one_account,
    shared_between,
)
from paydar.store.repos import AccountRow, Repos, StatementRow
from paydar.store.vault import Vault

Status = Literal["green", "amber", "red"]

# A month with no statement shows as a gap far wider than CSV edges or weekends.
_GAP_DAYS = 10
# Statements a day or so apart are consecutive; anything overlapping more is a copy.
_ADJACENT_DAYS = 1
_STALE_DAYS = 45
_SPOT_CHECK_ROWS = 10


@dataclass(frozen=True, slots=True)
class ChainBreak:
    prev_end: str
    next_start: str
    delta_cents: int


@dataclass(slots=True)
class AccountCheck:
    account_id: str
    label: str
    account_class: str
    statements: int = 0
    first_day: str | None = None
    last_day: str | None = None
    balance_cents: int | None = None
    balance_as_of: str | None = None
    reconciled: int = 0
    mismatched: int = 0
    unchecked: int = 0
    chain_breaks: list[ChainBreak] = field(default_factory=list)
    gaps: list[tuple[str, str]] = field(default_factory=list)
    copies_left: int = 0
    stale: bool = False
    balance_behind: bool = False
    credit_balance: bool = False


@dataclass(frozen=True, slots=True)
class SpotCheckRow:
    account_label: str
    post_date: str
    amount_cents: int
    description: str
    source_file: str


@dataclass(slots=True)
class DataCheckReport:
    status: Status
    accounts: list[AccountCheck]
    twins: list[tuple[str, str, int]]  # (label A, label B, shared rows)
    total_assets_cents: int
    total_liabilities_cents: int
    net_worth_cents: int
    as_of: str
    spot_check: list[SpotCheckRow]

    def counts(self) -> dict[str, int]:
        """Numbers only: safe to show or share (no names, amounts or descriptions)."""
        a = self.accounts
        return {
            "accounts": len(a),
            "statements": sum(x.statements for x in a),
            "rows_stored_twice": sum(x.copies_left for x in a),
            "twin_accounts": len(self.twins),
            "statements_reconciled": sum(x.reconciled for x in a),
            "statements_mismatched": sum(x.mismatched for x in a),
            "statements_unchecked": sum(x.unchecked for x in a),
            "balance_chain_breaks": sum(len(x.chain_breaks) for x in a),
            "missing_periods": sum(len(x.gaps) for x in a),
            "accounts_stale": sum(x.stale for x in a),
            "accounts_without_balance": sum(x.balance_cents is None for x in a),
            "accounts_with_old_balance": sum(x.balance_behind for x in a),
            "liabilities_with_credit_balance": sum(x.credit_balance for x in a),
        }


def _check_statements(check: AccountCheck, stmts: list[StatementRow]) -> None:
    by_end = sorted(stmts, key=lambda s: (s.period_end, s.created_at))
    check.statements = len(stmts)
    check.first_day = min(s.period_start for s in stmts)
    check.last_day = max(s.period_end for s in stmts)
    for s in stmts:
        if s.recon_status == "reconciled":
            check.reconciled += 1
        elif s.recon_status == "mismatch":
            check.mismatched += 1
        else:
            check.unchecked += 1
    with_balance = [s for s in by_end if s.closing_balance_cents is not None]
    if with_balance:
        check.balance_cents = with_balance[-1].closing_balance_cents
        check.balance_as_of = with_balance[-1].period_end
    if check.balance_as_of is not None:
        # Newer files without a balance (CSV) leave the shown balance behind the activity.
        behind = date.fromisoformat(check.last_day) - date.fromisoformat(check.balance_as_of)
        check.balance_behind = behind.days > _STALE_DAYS
    # Each closing balance must be the opening balance of the statement that follows it.
    # Copies of one period (a PDF and a QFX of the same month) overlap and are skipped as
    # predecessors, so the check still runs from one month to the next across them.
    stated = [
        s for s in by_end if s.opening_balance_cents is not None and s.balance_source == "statement"
    ]
    for nxt in stated:
        start = date.fromisoformat(nxt.period_start)
        before = [
            p
            for p in stated
            if p is not nxt
            and p.closing_balance_cents is not None
            and -_ADJACENT_DAYS <= (start - date.fromisoformat(p.period_end)).days <= _GAP_DAYS
        ]
        if not before or nxt.opening_balance_cents is None:
            continue
        prev = max(before, key=lambda p: (p.period_end, p.created_at))
        assert prev.closing_balance_cents is not None  # noqa: S101 - filtered just above
        delta = nxt.opening_balance_cents - prev.closing_balance_cents
        if delta != 0:
            check.chain_breaks.append(ChainBreak(prev.period_end, nxt.period_start, delta))
    # Months no file covers.
    spans = sorted(
        (date.fromisoformat(s.period_start), date.fromisoformat(s.period_end)) for s in stmts
    )
    covered_to = spans[0][1]
    for start, end in spans[1:]:
        if (start - covered_to).days > _GAP_DAYS:
            check.gaps.append((covered_to.isoformat(), start.isoformat()))
        covered_to = max(covered_to, end)


def _twins(
    accounts: list[AccountRow], stored: dict[str, list[Stored]]
) -> list[tuple[str, str, int]]:
    found: list[tuple[str, str, int]] = []
    for a, b in combinations(accounts, 2):
        if a.account_class != b.account_class:
            continue
        if a.last4 is not None and b.last4 is not None and a.last4 != b.last4:
            continue
        rows_a, rows_b = stored.get(a.account_id, []), stored.get(b.account_id, [])
        if not rows_a or not rows_b:
            continue
        # Ask both ways: the smaller history decides whether it is a copy of the other.
        for x, y in ((rows_a, rows_b), (rows_b, rows_a)):
            shared, considered, total = shared_between(x, y)
            if looks_like_one_account(shared, considered, total):
                found.append((a.display_label, b.display_label, shared))
                break
    return found


def _spot_check(conn: sqlite3.Connection, labels: dict[str, str]) -> list[SpotCheckRow]:
    if not labels:
        return []
    marks = ",".join("?" * len(labels))
    rows = conn.execute(
        f"""
        SELECT t.account_id, t.post_date, t.amount_cents, t.raw_description,
               COALESCE(l.source_name_hint, s.file_sha256)
        FROM transactions t
        JOIN statements s ON s.statement_id = t.statement_id
        LEFT JOIN ingestion_log l ON l.file_sha256 = s.file_sha256
        WHERE t.account_id IN ({marks})
        ORDER BY RANDOM() LIMIT ?
        """,  # noqa: S608 - only "?" placeholders are formatted in
        (*labels, _SPOT_CHECK_ROWS),
    ).fetchall()
    return [
        SpotCheckRow(labels[r[0]], r[1], r[2], r[3], r[4])
        for r in sorted(rows, key=lambda r: (r[0], r[1]))
    ]


def run_data_check(vault: Vault) -> DataCheckReport:
    """Check every active account. Changes nothing."""
    with vault.read() as conn:
        repos = Repos(conn)
        accounts = repos.list_accounts(active_only=True)
        statements = repos.list_statements()
        stored = load_all(conn)
        checks: list[AccountCheck] = []
        for acct in accounts:
            check = AccountCheck(acct.account_id, acct.display_label, acct.account_class)
            mine = [s for s in statements if s.account_id == acct.account_id]
            if mine:
                _check_statements(check, mine)
                check.copies_left = copies_left(stored.get(acct.account_id, []))
            check.credit_balance = (
                acct.account_class == "liability"
                and check.balance_cents is not None
                and check.balance_cents < 0
            )
            checks.append(check)
        twins = _twins(accounts, stored)
        spot = _spot_check(conn, {a.account_id: a.display_label for a in accounts})
        # Same snapshot as the rows above, so totals and accounts cannot disagree.
        worth = compute_net_worth(vault)

    newest = max((c.last_day for c in checks if c.last_day), default=None)
    for c in checks:
        if newest is not None and c.last_day is not None:
            c.stale = (
                date.fromisoformat(newest) - date.fromisoformat(c.last_day)
            ).days > _STALE_DAYS

    report = DataCheckReport(
        status="green",
        accounts=checks,
        twins=twins,
        total_assets_cents=worth.total_assets_cents,
        total_liabilities_cents=worth.total_liabilities_cents,
        net_worth_cents=worth.net_worth_cents,
        as_of=worth.as_of,
        spot_check=spot,
    )
    report.status = _status(report.counts())
    return report


def _status(n: dict[str, int]) -> Status:
    # Red: the numbers shown are wrong somewhere. Amber: something is missing or unverified.
    if n["rows_stored_twice"] or n["twin_accounts"] or n["statements_mismatched"]:
        return "red"
    if n["balance_chain_breaks"]:
        return "red"
    if (
        n["missing_periods"]
        or n["accounts_stale"]
        or n["accounts_without_balance"]
        or n["accounts_with_old_balance"]
        or n["liabilities_with_credit_balance"]
    ):
        return "amber"
    return "green"


_LABELS = {
    "accounts": "Accounts checked",
    "statements": "Statements",
    "rows_stored_twice": "Transactions stored twice (same one from two files)",
    "twin_accounts": "Pairs of accounts holding the same history",
    "statements_reconciled": "Statements whose math adds up",
    "statements_mismatched": "Statements whose math does NOT add up",
    "statements_unchecked": "Statements with no balances to check (most CSVs)",
    "balance_chain_breaks": "Closing balance not carried to the next statement",
    "missing_periods": "Periods with no statement",
    "accounts_stale": f"Accounts more than {_STALE_DAYS} days behind the newest",
    "accounts_without_balance": "Accounts with no balance at all",
    "accounts_with_old_balance": "Accounts whose balance is older than their newest file",
    "liabilities_with_credit_balance": "Cards or loans showing a credit (negative) balance",
}

_VERDICT = {
    "green": "GREEN: every check passed.",
    "amber": "AMBER: nothing double-counted, but something is missing or unverified.",
    "red": "RED: some numbers shown are wrong until fixed (see details).",
}


def summary_lines(report: DataCheckReport) -> list[str]:
    """Counts only: no names, amounts or descriptions, so safe to share."""
    lines = [f"Data Check: {_VERDICT[report.status]}"]
    lines += [f"  {_LABELS[k]}: {v}" for k, v in report.counts().items()]
    return lines


def _cell(text: str) -> str:
    """Text safe inside a markdown table cell."""
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ")


def _usd(cents: int | None) -> str:
    return "n/a" if cents is None else f"${cents / 100:,.2f}"


def render_report(report: DataCheckReport, stamp: str) -> str:
    """The full private report: account names, balances and sample transactions."""
    out = [f"# Paydar Data Check ({stamp})", "", _VERDICT[report.status], ""]
    out += [f"- {line.strip()}" for line in summary_lines(report)[1:]]
    out += [
        "",
        f"## Totals as of {report.as_of}",
        "",
        f"- Assets: {_usd(report.total_assets_cents)}",
        f"- Liabilities: {_usd(report.total_liabilities_cents)}",
        f"- Net worth: {_usd(report.net_worth_cents)}",
        "",
        "Compare each balance below with the bank's own latest statement.",
        "",
        "## Accounts",
        "",
        "| Account | Type | Statements | Covers | Balance | As of | Math ok/bad/unchecked "
        "| Stored twice | Flags |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for a in report.accounts:
        flags = [
            *(
                f"balance jump {_usd(b.delta_cents)} {b.prev_end}->{b.next_start}"
                for b in a.chain_breaks
            ),
            *(f"no statement {s}..{e}" for s, e in a.gaps),
            *(["stale"] if a.stale else []),
            *(["no balance"] if a.balance_cents is None else []),
            *(["balance older than newest file"] if a.balance_behind else []),
            *(["credit balance?"] if a.credit_balance else []),
        ]
        out.append(
            f"| {_cell(a.label)} | {a.account_class} | {a.statements} "
            f"| {a.first_day or '-'}..{a.last_day or '-'} | {_usd(a.balance_cents)} "
            f"| {a.balance_as_of or '-'} | {a.reconciled}/{a.mismatched}/{a.unchecked} "
            f"| {a.copies_left} | {'; '.join(flags)} |"
        )
    if report.twins:
        out += ["", "## Accounts that look like one account", ""]
        out += [f"- {a} and {b}: {n} transactions in common" for a, b, n in report.twins]
        out += ["", "Fix: run `paydar reimport` (it folds them into one and keeps your reviews)."]
    if any(a.copies_left for a in report.accounts):
        out += ["", "Transactions stored twice: run `paydar reimport` to keep one copy of each."]
    out += [
        "",
        "## Spot check",
        "",
        "Open each source file and confirm the row is there with this date and amount.",
        "",
        "| Account | Date | Amount | Description | File |",
        "|---|---|---|---|---|",
    ]
    out += [
        f"| {_cell(r.account_label)} | {r.post_date} | {_usd(r.amount_cents)} "
        f"| {_cell(r.description)} | {_cell(r.source_file)} |"
        for r in report.spot_check
    ]
    return "\n".join(out) + "\n"
