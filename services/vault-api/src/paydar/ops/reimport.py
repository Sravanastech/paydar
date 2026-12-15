"""Re-import statement files with the current parser while keeping the owner's review work.

Why: a file imported by an older parser keeps its old reading forever (re-scans skip
imported files). Re-import deletes that file's statements and transactions and imports
the file again, but first snapshots everything the owner decided on each transaction
(category chosen in the Review Queue, reviewed state, note, tags, splits, reimbursable)
and restores it onto the matching new transaction, so nothing is asked again.

All or nothing: snapshot, removal, every import and the restore run in one vault write
transaction. Any error, or any file that would not land as ``imported`` (it would ask for
an account or a holder again), rolls the whole run back and nothing changes.

Untouched: categorization rules, budgets, goals, people, manual balances, payroll, the
audit chain (each file gets a ``reimport_file`` event) and the stored original files.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from paydar_contracts.folder import PaydarPaths
from paydar_contracts.ids import new_job_id
from paydar_contracts.parse import ImportOutcome, ParseResult
from paydar_parser.worker import parse_file

from paydar.ingest.absorb import file_meta, files_by_sha, top_folder
from paydar.ingest.importer import CopyLink, import_parsed_in
from paydar.store.vault import Vault

# Files a previous (pre-transaction) version of this tool left half done are taken too.
_REIMPORTABLE = ("imported", "reimport_pending")


@dataclass
class _Annotation:
    file_id: str
    account_id: str
    post_date: str
    amount_cents: int
    merchant: str
    category_id: str | None  # only when the owner chose it
    reviewed: bool
    review_reason: str | None
    note: str | None
    is_reimbursable: bool
    tag_ids: list[str]
    splits: list[tuple[str, int, str | None]]

    @property
    def is_owner_work(self) -> bool:
        return bool(
            self.category_id is not None
            or self.note
            or self.is_reimbursable
            or self.tag_ids
            or self.splits
        )


@dataclass
class ReimportPlan:
    file_ids: list[str]
    statements: int
    transactions: int
    owner_annotations: int
    folders: dict[str, int]  # folder -> files


@dataclass
class ReimportResult:
    files: int = 0
    statements_removed: int = 0
    transactions_removed: int = 0
    transactions_imported: int = 0
    annotations_restored: int = 0
    annotations_unmatched: list[_Annotation] = field(default_factory=list)
    accounts_deactivated: int = 0
    goals_on_closed_accounts: int = 0
    transfers_unpaired: int = 0
    files_failed: int = 0


class ReimportBlocked(Exception):
    """Some files would not import cleanly; the run was rolled back."""

    def __init__(self, problems: list[tuple[str, str]]) -> None:
        self.problems = problems  # (folder, status)
        super().__init__(f"{len(problems)} file(s) would not import cleanly")


def _folder_label(path: Path, paths: PaydarPaths) -> str:
    return top_folder(path, paths.inbox) or "(loose)"


def _reimportable_inbox_files(
    paths: PaydarPaths, conn: sqlite3.Connection, folders: set[str] | None
) -> dict[str, Path]:
    marks = ",".join("?" * len(_REIMPORTABLE))
    wanted = {
        row[0]
        for row in conn.execute(
            f"SELECT file_sha256 FROM ingestion_log WHERE status IN ({marks})",  # noqa: S608
            _REIMPORTABLE,
        )
    }
    return files_by_sha(paths.inbox, wanted, folders=folders)


def plan_reimport(paths: PaydarPaths, vault: Vault, folders: set[str] | None) -> ReimportPlan:
    with vault.read() as conn:
        files = _reimportable_inbox_files(paths, conn, folders)
        ids = list(files)
        if not ids:
            return ReimportPlan([], 0, 0, 0, {})
        marks = ",".join("?" * len(ids))
        statements = conn.execute(
            f"SELECT COUNT(*) FROM statements WHERE file_sha256 IN ({marks})",  # noqa: S608
            ids,
        ).fetchone()[0]
        snapshot = _snapshot(conn, ids)
    by_folder: dict[str, int] = defaultdict(int)
    for path in files.values():
        by_folder[_folder_label(path, paths)] += 1
    return ReimportPlan(
        file_ids=ids,
        statements=statements,
        transactions=len(snapshot),
        owner_annotations=sum(a.is_owner_work for a in snapshot),
        folders=dict(sorted(by_folder.items())),
    )


def _file_tx_rows(
    conn: sqlite3.Connection, file_ids: list[str], extra_columns: str = ""
) -> list[sqlite3.Row]:
    """(file, account, tx_id, date, amount, merchant[, extra...]) rows, in date order."""
    marks = ",".join("?" * len(file_ids))
    extra = f", {extra_columns}" if extra_columns else ""
    return conn.execute(
        f"SELECT s.file_sha256, s.account_id, t.tx_id, t.post_date, t.amount_cents, "  # noqa: S608 - fixed columns, placeholders only
        f"t.normalized_merchant{extra} "
        f"FROM transactions t JOIN statements s ON s.statement_id = t.statement_id "
        f"WHERE s.file_sha256 IN ({marks}) ORDER BY t.post_date, t.occurrence_index, t.tx_id",
        file_ids,
    ).fetchall()


def _snapshot(conn: sqlite3.Connection, file_ids: list[str]) -> list[_Annotation]:
    """One annotation per existing transaction, in date order."""
    rows = _file_tx_rows(
        conn,
        file_ids,
        "t.category_id, t.categorization_source, t.needs_review, t.review_reason, t.note, "
        "t.is_reimbursable",
    )
    out: list[_Annotation] = []
    for r in rows:
        tx_id = r[2]
        owner_chose = r[7] == "user"
        out.append(
            _Annotation(
                file_id=r[0],
                account_id=r[1],
                post_date=r[3],
                amount_cents=r[4],
                merchant=r[5],
                category_id=r[6] if owner_chose else None,
                reviewed=owner_chose and not r[8],
                review_reason=r[9],
                note=r[10],
                is_reimbursable=bool(r[11]),
                tag_ids=[
                    t[0]
                    for t in conn.execute(
                        "SELECT tag_id FROM transaction_tags WHERE tx_id = ?", (tx_id,)
                    )
                ],
                splits=[
                    (s[0], s[1], s[2])
                    for s in conn.execute(
                        "SELECT category_id, amount_cents, note FROM transaction_splits "
                        "WHERE tx_id = ?",
                        (tx_id,),
                    )
                ],
            )
        )
    return out


def _remove_file(
    conn: sqlite3.Connection, vault: Vault, file_id: str
) -> tuple[int, int, list[str]]:
    tx_ids = [
        r[0]
        for r in conn.execute(
            "SELECT t.tx_id FROM transactions t JOIN statements s "
            "ON s.statement_id = t.statement_id WHERE s.file_sha256 = ?",
            (file_id,),
        )
    ]
    partners: list[str] = []
    if tx_ids:
        marks = ",".join("?" * len(tx_ids))
        # Partners of matched transfers point at rows we are removing: mark them unmatched
        # (the importer's own word for a transfer without its other side) so the transfer
        # pass can pair them with the re-read rows.
        partners = [
            r[0]
            for r in conn.execute(
                f"SELECT tx_id FROM transactions "  # noqa: S608
                f"WHERE matched_tx_id IN ({marks}) AND tx_id NOT IN ({marks})",
                [*tx_ids, *tx_ids],
            )
        ]
        conn.execute(
            f"UPDATE transactions SET transfer_status = 'unmatched', matched_tx_id = NULL "  # noqa: S608
            f"WHERE matched_tx_id IN ({marks}) AND tx_id NOT IN ({marks})",
            [*tx_ids, *tx_ids],
        )
        conn.execute(f"DELETE FROM transaction_tags WHERE tx_id IN ({marks})", tx_ids)  # noqa: S608
        conn.execute(f"DELETE FROM transaction_splits WHERE tx_id IN ({marks})", tx_ids)  # noqa: S608
        conn.execute(f"DELETE FROM transactions WHERE tx_id IN ({marks})", tx_ids)  # noqa: S608
    statements = conn.execute(
        "SELECT COUNT(*) FROM statements WHERE file_sha256 = ?", (file_id,)
    ).fetchone()[0]
    conn.execute("DELETE FROM holder_review WHERE file_sha256 = ?", (file_id,))
    conn.execute("DELETE FROM statements WHERE file_sha256 = ?", (file_id,))
    # Not "imported" any more, so the importer takes the file again.
    conn.execute(
        "UPDATE ingestion_log SET status = 'reimport_pending' WHERE file_sha256 = ?", (file_id,)
    )
    vault.append_audit(
        conn,
        "reimport_file",
        subject_id=file_id,
        payload={"statements_removed": statements, "transactions_removed": len(tx_ids)},
    )
    return statements, len(tx_ids), partners


_KeyFn = Callable[[str, str, str, int, str], tuple[str, ...]]

# Strictest first. Every pass runs over all annotations before the next one starts, so an
# exact match is never taken by another row's looser fallback. Never across accounts.
_PASSES: tuple[_KeyFn, ...] = (
    lambda f, a, d, amt, m: ("f", f, d, str(amt), m),  # same file, exact
    lambda f, a, d, amt, m: ("fl", f, d, str(amt)),  # same file, merchant read differently
    lambda f, a, d, amt, m: ("a", a, d, str(amt), m),  # same account (overlapping statements)
    lambda f, a, d, amt, m: ("al", a, d, str(amt)),
)


def _same_merchant_first(options: list[CopyLink], merchant: str) -> list[CopyLink]:
    """Kept rows with the skipped row's merchant come first; the rest keep their order."""
    return sorted(options, key=lambda lk: lk.normalized_merchant != merchant)


def _restore(
    conn: sqlite3.Connection,
    snapshot: list[_Annotation],
    file_ids: list[str],
    copy_links: list[CopyLink],
) -> tuple[int, list[_Annotation]]:
    """Put saved owner work back on the re-read rows."""
    new_rows = _file_tx_rows(conn, file_ids)
    used: set[str] = set()
    pending = [a for a in snapshot if a.is_owner_work]
    restored = 0
    for key_fn in _PASSES:
        index: dict[tuple[str, ...], list[str]] = defaultdict(list)
        for file_id, account_id, tx_id, post_date, amount, merchant in new_rows:
            index[key_fn(file_id, account_id, post_date, amount, merchant)].append(tx_id)
        still: list[_Annotation] = []
        for ann in pending:
            key = key_fn(ann.file_id, ann.account_id, ann.post_date, ann.amount_cents, ann.merchant)
            tx_id = next((t for t in index.get(key, []) if t not in used), None)
            if tx_id is None:
                still.append(ann)
                continue
            used.add(tx_id)
            _apply(conn, tx_id, ann)
            restored += 1
        pending = still
    # A row now skipped as a copy of another file's row: its owner work moves to the kept row.
    links: dict[tuple[str, str, int], list[CopyLink]] = defaultdict(list)
    for link in copy_links:
        links[(link.file_sha256, link.post_date, link.amount_cents)].append(link)
    still = []
    for ann in pending:
        options = links.get((ann.file_id, ann.post_date, ann.amount_cents), [])
        options = _same_merchant_first(options, ann.merchant)
        tx_id = next(
            (
                lk.kept_tx_id
                for lk in options
                if lk.kept_tx_id not in used and not _has_owner_work(conn, lk.kept_tx_id)
            ),
            None,
        )
        if tx_id is None:
            still.append(ann)
            continue
        used.add(tx_id)
        _apply(conn, tx_id, ann)
        restored += 1
    return restored, still


def _has_owner_work(conn: sqlite3.Connection, tx_id: str) -> bool:
    """The kept row already carries the owner's own work: never overwrite or add to it."""
    row = conn.execute(
        """
        SELECT categorization_source = 'user' OR note IS NOT NULL OR is_reimbursable = 1
            OR EXISTS (SELECT 1 FROM transaction_splits WHERE tx_id = t.tx_id)
            OR EXISTS (SELECT 1 FROM transaction_tags WHERE tx_id = t.tx_id)
        FROM transactions t WHERE t.tx_id = ?
        """,
        (tx_id,),
    ).fetchone()
    return bool(row and row[0])


def _apply(conn: sqlite3.Connection, tx_id: str, ann: _Annotation) -> None:
    if ann.category_id is not None:
        conn.execute(
            "UPDATE transactions SET category_id = ?, categorization_source = 'user', "
            "needs_review = ?, review_reason = ? WHERE tx_id = ?",
            (
                ann.category_id,
                0 if ann.reviewed else 1,
                None if ann.reviewed else ann.review_reason,
                tx_id,
            ),
        )
    conn.execute(
        "UPDATE transactions SET note = ?, is_reimbursable = ? WHERE tx_id = ?",
        (ann.note, int(ann.is_reimbursable), tx_id),
    )
    for tag_id in ann.tag_ids:
        conn.execute(
            "INSERT OR IGNORE INTO transaction_tags (tx_id, tag_id) VALUES (?, ?)", (tx_id, tag_id)
        )
    for category_id, amount, note in ann.splits:
        conn.execute(
            "INSERT INTO transaction_splits (split_id, tx_id, category_id, amount_cents, note) "
            "VALUES (?, ?, ?, ?, ?)",
            (new_job_id(), tx_id, category_id, amount, note),
        )


def _deactivate_empty_accounts(conn: sqlite3.Connection, touched: set[str]) -> list[str]:
    """Close accounts this run emptied (accounts already closed are not counted)."""
    closed: list[str] = []
    for account_id in sorted(touched):
        has_stmt = conn.execute(
            "SELECT 1 FROM statements WHERE account_id = ? LIMIT 1", (account_id,)
        ).fetchone()
        if has_stmt is None:
            conn.execute("UPDATE accounts SET is_active = 0 WHERE account_id = ?", (account_id,))
            closed.append(account_id)
    return closed


def _accounts_to_keep(
    conn: sqlite3.Connection, file_ids: list[str], old_accounts: dict[str, set[str]]
) -> dict[str, str]:
    """Files that must go back to their account: the owner placed them, or it is closed.

    Owner placements are read from the audit chain (``file_account_assigned`` events); a
    closed account keeps its history closed instead of reappearing as a new account.
    """
    marks = ",".join("?" * len(file_ids))
    assigned: dict[str, str] = {}
    for subject, payload in conn.execute(
        f"SELECT subject_id, payload_json FROM audit_events "  # noqa: S608
        f"WHERE event_type = 'file_account_assigned' AND subject_id IN ({marks}) ORDER BY seq",
        file_ids,
    ):
        account_id = json.loads(payload).get("account_id")
        if isinstance(account_id, str):
            assigned[subject] = account_id  # the latest placement wins
    closed = {r[0] for r in conn.execute("SELECT account_id FROM accounts WHERE is_active = 0")}
    keep: dict[str, str] = {}
    for sha in file_ids:
        accts = old_accounts.get(sha, set())
        if len(accts) != 1:
            continue
        (only,) = accts
        if assigned.get(sha) == only or only in closed:
            keep[sha] = only
    return keep


def _accounts_by_file(conn: sqlite3.Connection, file_ids: list[str]) -> dict[str, set[str]]:
    marks = ",".join("?" * len(file_ids))
    out: dict[str, set[str]] = defaultdict(set)
    for sha, account_id in conn.execute(
        f"SELECT file_sha256, account_id FROM statements WHERE file_sha256 IN ({marks})",  # noqa: S608
        file_ids,
    ):
        out[sha].add(account_id)
    return out


def _import_one(  # noqa: PLR0913 - one file's whole placement context
    vault: Vault,
    conn: sqlite3.Connection,
    parsed: ParseResult,
    path: Path,
    old_accounts: set[str] | None,
    *,
    keep: str | None,
    copy_links: list[CopyLink],
) -> ImportOutcome:
    """Import one file into the right account.

    ``keep`` (owner-placed or closed account) wins outright. Otherwise Paydar's own
    placement comes first so better readings win (a merged card split by its newly read
    card numbers); only when it would ask "which account is this?" does a single-account
    file return to its old account.
    """
    meta = file_meta(path, parsed.file_sha256)
    if keep is not None:
        return import_parsed_in(
            vault,
            conn,
            parsed,
            meta,
            inbox_mode="retain",
            force_account_id=keep,
            copy_links=copy_links,
        )
    links_before = len(copy_links)
    conn.execute("SAVEPOINT reimport_one")
    outcome = import_parsed_in(
        vault,
        conn,
        parsed,
        meta,
        auto_create_account=True,
        inbox_mode="retain",
        copy_links=copy_links,
    )
    if outcome.status == "awaiting_account" and old_accounts and len(old_accounts) == 1:
        conn.execute("ROLLBACK TO reimport_one")
        del copy_links[links_before:]
        outcome = import_parsed_in(
            vault,
            conn,
            parsed,
            meta,
            auto_create_account=True,
            inbox_mode="retain",
            force_account_id=next(iter(old_accounts)),
            copy_links=copy_links,
        )
    conn.execute("RELEASE reimport_one")
    return outcome


def run_reimport(
    paths: PaydarPaths,
    vault: Vault,
    folders: set[str] | None,
    *,
    profiles_dir: Path | None = None,
) -> ReimportResult:
    """Remove and re-import every imported Inbox file (optionally only some folders).

    Raises ``ReimportBlocked`` (vault unchanged) when any file would not import cleanly.
    """
    result = ReimportResult()
    with vault.read() as conn:
        files = _reimportable_inbox_files(paths, conn, folders)
    if not files:
        return result

    # Parse first, outside the lock: a file the current parser cannot read is left as it is.
    parsed: dict[str, ParseResult] = {}
    for sha, path in files.items():
        res = parse_file(path, job_id=new_job_id(), expected_sha256=sha, profiles_dir=profiles_dir)
        if isinstance(res, ParseResult) and res.statements:
            parsed[sha] = res
        else:
            result.files_failed += 1
    ids = list(parsed)
    if not ids:
        return result

    with vault.write() as conn:  # one transaction: any exception rolls everything back
        snapshot = _snapshot(conn, ids)
        old_accounts = _accounts_by_file(conn, ids)
        keep = _accounts_to_keep(conn, ids, old_accounts)
        active = {r[0] for r in conn.execute("SELECT account_id FROM accounts WHERE is_active")}
        touched = set().union(*old_accounts.values()) & active
        partners: list[str] = []
        for sha in ids:
            stmts, txs, unlinked = _remove_file(conn, vault, sha)
            result.statements_removed += stmts
            result.transactions_removed += txs
            partners.extend(unlinked)

        problems: list[tuple[str, str]] = []
        copy_links: list[CopyLink] = []

        # Oldest first, so statements without an opening balance can chain from the prior one.
        # Within one period, files with a printed account number go first: a CSV without one
        # then finds that account by its content instead of keeping a twin account alive.
        def _order(sha: str) -> tuple[date, bool]:
            stmts = parsed[sha].statements
            return (
                min(st.period_end for st in stmts),
                any(st.account_hint.last4 is None for st in stmts),
            )

        for sha in sorted(ids, key=_order):
            outcome = _import_one(
                vault,
                conn,
                parsed[sha],
                files[sha],
                old_accounts.get(sha),
                keep=keep.get(sha),
                copy_links=copy_links,
            )
            if outcome.status != "imported":
                problems.append((_folder_label(files[sha], paths), outcome.status))
                continue
            result.files += 1
            result.transactions_imported += outcome.rows_inserted
        if problems:
            raise ReimportBlocked(problems)

        restored, unmatched = _restore(conn, snapshot, ids, copy_links)
        result.annotations_restored = restored
        result.annotations_unmatched = unmatched
        closed = _deactivate_empty_accounts(conn, touched)
        result.accounts_deactivated = len(closed)
        result.goals_on_closed_accounts = _count_in(
            conn, "SELECT COUNT(*) FROM goals WHERE linked_account_id IN ({})", closed
        )
        result.transfers_unpaired = _count_in(
            conn,
            "SELECT COUNT(*) FROM transactions WHERE transfer_status = 'unmatched' "
            "AND tx_id IN ({})",
            partners,
        )
    return result


def _count_in(conn: sqlite3.Connection, sql: str, ids: list[str]) -> int:
    if not ids:
        return 0
    row = conn.execute(sql.format(",".join("?" * len(ids))), ids).fetchone()
    return int(row[0])
