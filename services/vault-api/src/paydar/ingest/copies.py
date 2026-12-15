"""Keep one copy of each transaction when several files cover the same account and period.

Built on ``paydar.ledger.copies.pair_copies``:
- ``copied_rows``: which rows of a new statement are already stored from another file.
- ``account_by_content``: which account a statement belongs to when its account number
  does not say (a CSV export has none), judged by the rows it shares with stored ones.
- ``copies_left`` / ``shared_between``: the same questions asked of stored data (Data Check).

Two statements count as copies of each other only where their periods overlap by at least
``_MIN_OVERLAP_DAYS``: consecutive statements that share a boundary day hold different
transactions, and two same-amount charges near that day must not be merged. $0.00 rows
(informational lines) never count as a shared transaction.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date

from paydar.ledger.copies import Row, overlap, pair_copies
from paydar.store.repos import AccountRow

# A statement belongs to another account only when most of its rows, and at least a few,
# are already there: two different real accounts never share most of their history.
_MIN_SHARED_ROWS = 3
_MIN_SHARED_FRACTION = 0.8
# ...and only when the stored periods cover at least half of the new statement's rows, so a
# long CSV that grazes another account's month is never pulled in on a few rows.
_MIN_COVERED_FRACTION = 0.5
_MIN_OVERLAP_DAYS = 5


@dataclass(frozen=True, slots=True)
class Stored:
    """A stored transaction with the statement it came from."""

    statement_id: str
    file_sha256: str
    period_start: date
    period_end: date
    created_at: str
    recon_status: str
    tx_id: str
    row: Row


_SELECT = """
    SELECT s.statement_id, s.file_sha256, s.period_start, s.period_end, s.created_at,
           s.recon_status, t.tx_id, t.amount_cents, t.tx_date, t.post_date, t.account_id
    FROM transactions t JOIN statements s ON s.statement_id = t.statement_id
"""


def _stored(r: sqlite3.Row | tuple[object, ...]) -> Stored:
    return Stored(
        statement_id=str(r[0]),
        file_sha256=str(r[1]),
        period_start=date.fromisoformat(str(r[2])),
        period_end=date.fromisoformat(str(r[3])),
        created_at=str(r[4]),
        recon_status=str(r[5]),
        tx_id=str(r[6]),
        row=Row(int(str(r[7])), date.fromisoformat(str(r[8])), date.fromisoformat(str(r[9]))),
    )


def _stored_rows(
    conn: sqlite3.Connection,
    account_id: str,
    period_start: date,
    period_end: date,
    file_sha256: str,
) -> list[Stored]:
    """Rows of the account from other files' statements whose periods overlap this one."""
    rows = conn.execute(
        _SELECT + "WHERE t.account_id = ? AND s.period_start <= ? AND s.period_end >= ? "
        "AND s.file_sha256 != ? ORDER BY s.period_start, s.statement_id, t.tx_id",
        (account_id, period_end.isoformat(), period_start.isoformat(), file_sha256),
    ).fetchall()
    return [_stored(r) for r in rows]


def load_all(conn: sqlite3.Connection) -> dict[str, list[Stored]]:
    """Every stored row, by account, in one read (Data Check)."""
    out: dict[str, list[Stored]] = defaultdict(list)
    for r in conn.execute(_SELECT + "ORDER BY s.created_at, s.statement_id, t.tx_id"):
        out[str(r[10])].append(_stored(r))
    return out


def _window(a_start: date, a_end: date, b_start: date, b_end: date) -> tuple[date, date] | None:
    """The shared period of two statements, if long enough to hold copies."""
    shared = overlap(a_start, a_end, b_start, b_end)
    if shared is None or (shared[1] - shared[0]).days + 1 < _MIN_OVERLAP_DAYS:
        return None
    return shared


def _match(
    stored: Iterable[Stored], period_start: date, period_end: date, rows: Sequence[Row]
) -> tuple[dict[int, str], int]:
    """(new row index -> stored tx_id, how many new rows fell inside a shared period)."""
    by_statement: dict[str, list[Stored]] = defaultdict(list)
    for s in stored:
        by_statement[s.statement_id].append(s)
    found: dict[int, str] = {}
    considered: set[int] = set()
    for group in by_statement.values():
        window = _window(period_start, period_end, group[0].period_start, group[0].period_end)
        if window is None:
            continue
        new_idx = [i for i, r in enumerate(rows) if r.amount_cents and r.in_window(*window)]
        considered.update(new_idx)
        open_idx = [i for i in new_idx if i not in found]
        theirs = [s for s in group if s.row.amount_cents and s.row.in_window(*window)]
        for i, j in pair_copies([rows[i] for i in open_idx], [s.row for s in theirs]):
            found[open_idx[i]] = theirs[j].tx_id
    return found, len(considered)


def copied_rows(  # noqa: PLR0913
    conn: sqlite3.Connection,
    account_id: str,
    period_start: date,
    period_end: date,
    rows: Sequence[Row],
    *,
    file_sha256: str,
    trusted: bool,
) -> dict[int, str]:
    """New row index -> tx_id of the same transaction already stored from another file.

    A copy stored from a statement whose math failed is untrusted and left out of spending;
    a trusted new copy must not be dropped in its favour, or that month never counts.
    """
    stored = _stored_rows(conn, account_id, period_start, period_end, file_sha256)
    if trusted:
        stored = [s for s in stored if s.recon_status != "mismatch"]
    return _match(stored, period_start, period_end, rows)[0]


def has_rows_in(conn: sqlite3.Connection, account_id: str, start: date, end: date) -> bool:
    row = conn.execute(
        "SELECT 1 FROM transactions WHERE account_id = ? AND post_date BETWEEN ? AND ? LIMIT 1",
        (account_id, start.isoformat(), end.isoformat()),
    ).fetchone()
    return row is not None


def looks_like_one_account(shared: int, considered: int, total: int) -> bool:
    """Most of the covered rows match, enough of them, and the coverage is not a sliver."""
    return (
        shared >= _MIN_SHARED_ROWS
        and shared >= _MIN_SHARED_FRACTION * considered
        and considered >= _MIN_COVERED_FRACTION * total
    )


def account_by_content(  # noqa: PLR0913
    conn: sqlite3.Connection,
    accounts: Sequence[AccountRow],
    *,
    account_class: str,
    last4: str | None,
    period_start: date,
    period_end: date,
    rows: Sequence[Row],
    file_sha256: str,
) -> AccountRow | None:
    """The one account this statement clearly copies, or None when unclear."""
    total = sum(1 for r in rows if r.amount_cents)
    strong: list[AccountRow] = []
    for acct in accounts:
        if not acct.is_active or acct.account_class != account_class:
            continue
        if last4 is not None and acct.last4 is not None and acct.last4 != last4:
            continue  # a printed number that disagrees is never the same account
        stored = _stored_rows(conn, acct.account_id, period_start, period_end, file_sha256)
        found, considered = _match(stored, period_start, period_end, rows)
        if looks_like_one_account(len(found), considered, total):
            strong.append(acct)
    return strong[0] if len(strong) == 1 else None


def _by_statement(stored: list[Stored]) -> dict[str, list[Stored]]:
    out: dict[str, list[Stored]] = defaultdict(list)
    for s in stored:
        out[s.statement_id].append(s)
    return out


def copies_left(stored: list[Stored]) -> int:
    """Rows stored twice in one account's history (same transaction from two files)."""
    groups = _by_statement(stored)
    order = sorted(groups, key=lambda sid: (groups[sid][0].created_at, sid))
    total = 0
    for n, sid in enumerate(order):
        head = groups[sid][0]
        earlier = [
            x for prev in order[:n] for x in groups[prev] if x.file_sha256 != head.file_sha256
        ]
        mine = [x.row for x in groups[sid]]
        total += len(_match(earlier, head.period_start, head.period_end, mine)[0])
    return total


def shared_between(stored_a: list[Stored], stored_b: list[Stored]) -> tuple[int, int, int]:
    """(A's rows also in B, A's rows inside B's periods, A's non-zero rows)."""
    shared = considered = total = 0
    for group in _by_statement(stored_a).values():
        head = group[0]
        theirs = [x for x in stored_b if x.file_sha256 != head.file_sha256]
        rows = [x.row for x in group]
        found, seen = _match(theirs, head.period_start, head.period_end, rows)
        shared += len(found)
        considered += seen
        total += sum(1 for r in rows if r.amount_cents)
    return shared, considered, total
