"""Transactions ledger search, inline editing, and formula-safe CSV export."""

from __future__ import annotations

import csv
import io
import os
import secrets
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC
from pathlib import Path

from paydar_contracts.clock import Clock, SystemClock
from paydar_contracts.folder import PaydarPaths

from paydar.categorize.rules import categorize_and_learn
from paydar.ledger.models import AccountClass
from paydar.ledger.money import user_cents
from paydar.store.repos import AccountRow, CategoryRow, Repos, TransactionRow
from paydar.store.vault import Vault

_CENTS_PER_DOLLAR = 100
_MAX_NOTE_LENGTH = 500
_EXPORT_LIMIT = 100_000
_DIR_MODE_0700 = 0o700
_FILE_MODE_0600 = 0o600
_FORMULA_PREFIXES: tuple[str, ...] = ("=", "+", "-", "@", "\t", "\r")
_CSV_HEADERS: tuple[str, ...] = (
    "tx_date",
    "post_date",
    "account",
    "merchant",
    "description",
    "category",
    "direction",
    "amount_usd",
    "reimbursable",
    "note",
    "tags",
)
_TAG_SEPARATOR = "; "


@dataclass(frozen=True, slots=True)
class TransactionView:
    """Enriched ledger row for search, display, editing, and export."""

    tx_id: str
    account_id: str
    account_label: str
    tx_date: str
    post_date: str
    raw_description: str
    normalized_merchant: str
    amount_cents: int
    user_amount_cents: int
    category_id: str
    category_name: str
    direction: str
    needs_review: bool
    is_reimbursable: bool
    note: str | None
    tags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TransactionPage:
    """Paginated ledger query result with exact integer-cent totals."""

    items: tuple[TransactionView, ...]
    total_count: int
    filtered_net_cents: int


def _to_transaction_view(
    tx: TransactionRow,
    accounts: dict[str, AccountRow],
    categories: dict[str, CategoryRow],
    tags: tuple[str, ...] = (),
) -> TransactionView:
    acct = accounts.get(tx.account_id)
    if acct is not None:
        account_label = acct.display_label
        computed_user_cents = user_cents(AccountClass(acct.account_class), tx.amount_cents)
    else:
        account_label = tx.account_id
        computed_user_cents = tx.amount_cents

    cat = categories.get(tx.category_id)
    category_name = cat.name if cat is not None else tx.category_id

    return TransactionView(
        tx_id=tx.tx_id,
        account_id=tx.account_id,
        account_label=account_label,
        tx_date=tx.tx_date,
        post_date=tx.post_date,
        raw_description=tx.raw_description,
        normalized_merchant=tx.normalized_merchant,
        amount_cents=tx.amount_cents,
        user_amount_cents=computed_user_cents,
        category_id=tx.category_id,
        category_name=category_name,
        direction=tx.direction,
        needs_review=tx.needs_review,
        is_reimbursable=tx.is_reimbursable,
        note=tx.note,
        tags=tags,
    )


def _tags_by_tx(conn: sqlite3.Connection) -> dict[str, list[tuple[str, str]]]:
    """Map tx_id to its (tag_id, name) pairs, ordered by tag name."""
    rows = conn.execute(
        """
        SELECT tt.tx_id, t.tag_id, t.name FROM transaction_tags tt
        JOIN tags t ON t.tag_id = tt.tag_id ORDER BY t.name ASC
        """
    ).fetchall()
    out: dict[str, list[tuple[str, str]]] = {}
    for row in rows:
        out.setdefault(str(row["tx_id"]), []).append((str(row["tag_id"]), str(row["name"])))
    return out


def _matches_tag(tx_id: str, tag: str, tags_by_tx: Mapping[str, list[tuple[str, str]]]) -> bool:
    needle = tag.lower()
    return any(
        tag_id == tag or name.lower() == needle for tag_id, name in tags_by_tx.get(tx_id, ())
    )


def _matches_search(tx: TransactionRow, needle: str) -> bool:
    if needle in tx.normalized_merchant.lower():
        return True
    if needle in tx.raw_description.lower():
        return True
    return tx.note is not None and needle in tx.note.lower()


def query_transactions(  # noqa: PLR0913
    vault: Vault,
    *,
    q: str = "",
    account_id: str | None = None,
    category_id: str | None = None,
    period: str | None = None,
    direction: str | None = None,
    limit: int = 200,
    offset: int = 0,
    tag: str | None = None,
) -> TransactionPage:
    """Search, filter, sort, and paginate vault transactions with exact integer cents.

    ``tag`` matches a tag_id exactly or a tag name case-insensitively.
    """
    tag_norm = tag.strip() if tag is not None else ""
    needle = q.strip().lower()
    period_prefix = period.strip() if period is not None else ""
    direction_norm = direction.strip().lower() if direction is not None else ""
    safe_limit = max(0, limit)
    safe_offset = max(0, offset)

    with vault.read() as conn:
        repos = Repos(conn)
        accounts = {a.account_id: a for a in repos.list_accounts(active_only=False)}
        categories = {c.category_id: c for c in repos.list_categories(active_only=False)}
        raw_txs = repos.list_transactions(
            account_id=account_id or None,
            category_id=category_id or None,
        )
        tags_by_tx = _tags_by_tx(conn)

    matched: list[TransactionView] = []
    for tx in raw_txs:
        if period_prefix and not tx.tx_date.startswith(period_prefix):
            continue
        if direction_norm and tx.direction.lower() != direction_norm:
            continue
        if needle and not _matches_search(tx, needle):
            continue
        if tag_norm and not _matches_tag(tx.tx_id, tag_norm, tags_by_tx):
            continue
        tag_names = tuple(name for _, name in tags_by_tx.get(tx.tx_id, ()))
        matched.append(_to_transaction_view(tx, accounts, categories, tag_names))

    matched.sort(key=lambda item: (item.tx_date, item.post_date, item.tx_id), reverse=True)
    total_count = len(matched)
    filtered_net_cents = sum(item.user_amount_cents for item in matched)
    page_items = tuple(matched[safe_offset : safe_offset + safe_limit])

    return TransactionPage(
        items=page_items,
        total_count=total_count,
        filtered_net_cents=filtered_net_cents,
    )


def update_transaction(  # noqa: PLR0913
    vault: Vault,
    tx_id: str,
    *,
    category_id: str | None = None,
    note: str | None = None,
    is_reimbursable: bool | None = None,
    create_rule: bool = False,
    tag_ids: Sequence[str] | None = None,
) -> tuple[TransactionView, str | None, int]:
    """Update a transaction's category, note, reimbursable flag and/or tag set, with audit.

    ``tag_ids`` replaces the transaction's tags (an empty sequence removes them all).
    """
    if note is not None and len(note) > _MAX_NOTE_LENGTH:
        msg = f"Note exceeds maximum length of {_MAX_NOTE_LENGTH} characters"
        raise ValueError(msg)

    rule_id: str | None = None
    retroactive_count = 0

    if category_id is not None:
        rule_id, retroactive_count = categorize_and_learn(
            vault,
            tx_id,
            category_id,
            create_rule=create_rule,
        )

    with vault.write() as conn:
        repos = Repos(conn)
        existing = repos.get_transaction(tx_id)
        if existing is None:
            msg = f"Transaction not found: {tx_id}"
            raise KeyError(msg)

        if note is not None or is_reimbursable is not None:
            next_note = (note.strip() or None) if note is not None else existing.note
            next_reimbursable = (
                is_reimbursable if is_reimbursable is not None else existing.is_reimbursable
            )
            conn.execute(
                """
                UPDATE transactions
                SET note = ?, is_reimbursable = ?
                WHERE tx_id = ?
                """,
                (next_note, 1 if next_reimbursable else 0, tx_id),
            )

        if tag_ids is not None:
            known = {t.tag_id for t in repos.list_tags()}
            unknown = sorted(set(tag_ids) - known)
            if unknown:
                msg = f"Tag not found: {unknown[0]}"
                raise KeyError(msg)
            for existing_tag in repos.list_tags_for_transaction(tx_id):
                repos.untag_transaction(tx_id, existing_tag.tag_id)
            for tag_id in dict.fromkeys(tag_ids):
                repos.tag_transaction(tx_id, tag_id)

        updated = repos.get_transaction(tx_id)
        if updated is None:  # pragma: no cover - defensive guard
            msg = f"Transaction not found after update: {tx_id}"
            raise KeyError(msg)

        accounts = {a.account_id: a for a in repos.list_accounts(active_only=False)}
        categories = {c.category_id: c for c in repos.list_categories(active_only=False)}
        tag_names = tuple(t.name for t in repos.list_tags_for_transaction(tx_id))
        view = _to_transaction_view(updated, accounts, categories, tag_names)

        vault.append_audit(
            conn,
            "tx_updated",
            subject_id=tx_id,
            payload={
                "tx_id": tx_id,
                "category_id": updated.category_id,
                "is_reimbursable": updated.is_reimbursable,
                "note_updated": note is not None,
                "tags_updated": tag_ids is not None,
            },
        )

    return view, rule_id, retroactive_count


def _neutralize_csv_text(value: str) -> str:
    """Prefix spreadsheet formula trigger characters with a single quote."""
    if value and value[0] in _FORMULA_PREFIXES:
        return f"'{value}"
    return value


def _format_amount_usd(cents: int) -> str:
    """Format exact integer cents as signed decimal USD without floating-point arithmetic."""
    sign = "-" if cents < 0 else ""
    dollars, remainder = divmod(abs(cents), _CENTS_PER_DOLLAR)
    return f"{sign}{dollars}.{remainder:02d}"


def _atomic_write_0600(path: Path, data: bytes) -> None:
    tmp_path = path.parent / f".{path.name}.{secrets.token_hex(6)}.tmp"
    fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, _FILE_MODE_0600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, _FILE_MODE_0600)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def export_transactions_csv(  # noqa: PLR0913
    vault: Vault,
    paths: PaydarPaths,
    *,
    q: str = "",
    account_id: str | None = None,
    category_id: str | None = None,
    period: str | None = None,
    direction: str | None = None,
    clock: Clock | None = None,
    tag: str | None = None,
) -> tuple[Path, int]:
    """Export filtered transactions to a 0600 formula-safe UTF-8 CSV inside paths.exports."""
    page = query_transactions(
        vault,
        q=q,
        account_id=account_id,
        category_id=category_id,
        period=period,
        direction=direction,
        limit=_EXPORT_LIMIT,
        offset=0,
        tag=tag,
    )

    clk = clock or SystemClock()
    ts = clk.now().astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    filename = f"paydar-export-{ts}.csv"

    paths.exports.mkdir(parents=True, exist_ok=True)
    paths.exports.chmod(_DIR_MODE_0700)

    export_dir_resolved = paths.exports.resolve()
    export_path = paths.exports / filename
    if export_path.resolve().parent != export_dir_resolved:
        msg = f"Export path escapes exports directory: {export_path}"
        raise ValueError(msg)

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(_CSV_HEADERS)
    for item in page.items:
        writer.writerow(
            [
                _neutralize_csv_text(item.tx_date),
                _neutralize_csv_text(item.post_date),
                _neutralize_csv_text(item.account_label),
                _neutralize_csv_text(item.normalized_merchant),
                _neutralize_csv_text(item.raw_description),
                _neutralize_csv_text(item.category_name),
                _neutralize_csv_text(item.direction),
                _format_amount_usd(item.user_amount_cents),
                "true" if item.is_reimbursable else "false",
                _neutralize_csv_text(item.note or ""),
                _neutralize_csv_text(_TAG_SEPARATOR.join(item.tags)),
            ]
        )

    _atomic_write_0600(export_path, buf.getvalue().encode("utf-8"))
    count = len(page.items)

    with vault.write() as conn:
        vault.append_audit(
            conn,
            "export_created",
            payload={"row_count": count},
        )

    return export_path, count
