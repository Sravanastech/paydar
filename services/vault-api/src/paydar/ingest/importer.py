"""Statement importer, reconciliation, deduplication, transfer matching, and inbox scan."""

from __future__ import annotations

import hashlib
import logging
import shutil
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

from paydar_contracts.clock import utc_ts
from paydar_contracts.folder import PaydarPaths
from paydar_contracts.ids import new_ulid
from paydar_contracts.parse import (
    AttentionReason,
    FileMeta,
    ImportOutcome,
    InboxMode,
    IngestStatus,
    ParseError,
    ParseErrorCode,
    ParseResult,
    ReconStatus,
)
from paydar_parser.worker import parse_file

from paydar.ingest.accounts import (
    account_class_for_type,
    build_display_label,
    resolve_account,
)
from paydar.ledger.dedupe import (
    assign_occurrence_indexes,
    dedupe_key,
    mask_card_numbers,
    normalize_for_hash,
    normalize_merchant,
)
from paydar.ledger.models import (
    AccountClass,
    AccountType,
    Direction,
    KindHint,
    ReconRow,
    StatementFacts,
    TransferLine,
    TxStatus,
)
from paydar.ledger.money import user_cents
from paydar.ledger.reconcile import reconcile
from paydar.ledger.transfers import classify_direction, detect_transfer_pattern, match_transfers
from paydar.logs import log_event
from paydar.store.repos import (
    AccountRow,
    NewAccount,
    NewIngestionLog,
    NewStatement,
    NewTransaction,
    Repos,
)
from paydar.store.vault import Vault

_LOGGER = logging.getLogger("paydar.ingest")
_MAX_OPENING_GAP_DAYS = 5
_MEDIA_TYPE_BY_FORMAT: dict[str, str] = {
    "ofx": "application/x-ofx",
    "qfx": "application/x-qfx",
    "csv": "text/csv",
    "pdf": "application/pdf",
    "pdf_ocr": "application/pdf",
}
_CONTENT_FREE_REASONS: dict[ParseErrorCode, str] = {
    "needs_password": "Statement file is password protected.",
    "no_parser": "No matching statement parser profile was found.",
    "unsupported_type": "Unsupported file type.",
    "oversize": "File exceeds maximum allowed size.",
    "symlink_refused": "Symbolic links are not accepted.",
    "hash_mismatch": "File changed while being read.",
    "not_found": "File was not found.",
    "path_escape": "File path is outside the allowed inbox.",
    "rejected_limits": "File exceeded parser safety limits.",
    "parse_failed": "File could not be parsed cleanly.",
    "internal_error": "Internal parser error occurred.",
}

CategorizerFn = Callable[[str, str], tuple[str, str, bool]]


def _error_to_status_and_reason(code: ParseErrorCode) -> tuple[IngestStatus, AttentionReason]:
    if code == "needs_password":
        return "needs_password", "needs_password"
    if code in ("no_parser", "unsupported_type"):
        return "no_parser", "unknown_institution"
    if code in ("oversize", "rejected_limits"):
        return "rejected_limits", "parse_failed"
    return "parse_failed", "parse_failed"


def _write_content_free_readme(dest_dir: Path, filename: str, error_code: ParseErrorCode) -> None:
    reason = _CONTENT_FREE_REASONS.get(error_code, "File could not be imported automatically.")
    body = (
        "Paydar could not import this file automatically.\n"
        f"Reason: {reason}\n"
        "Please check the file and place a supported export back into Inbox.\n"
    )
    readme_path = dest_dir / f"{filename}.README.txt"
    readme_path.write_text(body, encoding="utf-8")


def unique_dest_path(target_dir: Path, filename: str) -> Path:
    """Return a non-existing path in target_dir for filename (`name_dupN.ext` on clash)."""
    dest = target_dir / filename
    if not dest.exists():
        return dest
    stem = dest.stem
    suffix = dest.suffix
    counter = 1
    while True:
        candidate = target_dir / f"{stem}_dup{counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def _move_to_needs_attention(
    file_path: Path,
    needs_attention_dir: Path,
    error_code: ParseErrorCode,
) -> None:
    needs_attention_dir.mkdir(parents=True, exist_ok=True)
    target = unique_dest_path(needs_attention_dir, file_path.name)
    shutil.move(str(file_path), str(target))
    _write_content_free_readme(needs_attention_dir, target.name, error_code)


def _is_hidden_relative(path: Path, root: Path) -> bool:
    rel_parts = path.relative_to(root).parts
    return any(part.startswith(".") for part in rel_parts)


def _resolve_opening_balance(
    repos: Repos,
    account_id: str,
    period_start: date,
    parsed_opening: int | None,
) -> int | None:
    if parsed_opening is not None:
        return parsed_opening

    prior_stmts = repos.list_statements(account_id=account_id)
    for stmt in prior_stmts:
        if stmt.closing_balance_cents is None:
            continue
        prev_end = date.fromisoformat(stmt.period_end)
        gap_days = (period_start - prev_end).days
        if 0 <= gap_days <= _MAX_OPENING_GAP_DAYS:
            return stmt.closing_balance_cents
    return None


def _reconcile_transfers_in_db(repos: Repos) -> int:
    accounts_by_id = {a.account_id: a for a in repos.list_accounts(active_only=False)}
    all_txs = repos.list_transactions()
    transfer_lines: list[TransferLine] = []

    for tx in all_txs:
        if tx.status != "posted" or tx.transfer_status == "matched":
            continue
        acct = accounts_by_id.get(tx.account_id)
        if acct is None:
            continue
        u_cents = user_cents(AccountClass(acct.account_class), tx.amount_cents)
        is_candidate = tx.direction == "transfer" or detect_transfer_pattern(tx.raw_description)
        transfer_lines.append(
            TransferLine(
                line_id=tx.tx_id,
                tx_id=tx.tx_id,
                account_id=tx.account_id,
                account_type=AccountType(acct.account_type),
                post_date=date.fromisoformat(tx.post_date),
                user_cents=u_cents,
                raw_description=tx.raw_description,
                is_candidate=is_candidate,
                last4=acct.last4,
                label=acct.display_label,
            )
        )

    result = match_transfers(transfer_lines)
    for out_id, in_id in result.pairs:
        repos._conn.execute(
            """
            UPDATE transactions
            SET direction = 'transfer',
                transfer_status = 'matched',
                matched_tx_id = ?,
                category_id = 'internal_transfer',
                categorization_source = 'transfer',
                needs_review = 0,
                review_reason = NULL
            WHERE tx_id = ?
            """,
            (in_id, out_id),
        )
        repos._conn.execute(
            """
            UPDATE transactions
            SET direction = 'transfer',
                transfer_status = 'matched',
                matched_tx_id = ?,
                category_id = 'internal_transfer',
                categorization_source = 'transfer',
                needs_review = 0,
                review_reason = NULL
            WHERE tx_id = ?
            """,
            (out_id, in_id),
        )
    return len(result.pairs)


def import_parsed(  # noqa: PLR0913, PLR0915
    vault: Vault,
    parsed: ParseResult,
    meta: FileMeta,
    *,
    auto_create_account: bool = False,
    categorizer: CategorizerFn | None = None,
    raw_bytes: bytes | None = None,
) -> ImportOutcome:
    """Import a parsed statement bundle into the vault with reconciliation, dedupe, and transfers."""
    total_rows = sum(len(s.rows) for s in parsed.statements)

    with vault.read() as conn:
        existing_log = Repos(conn).get_ingestion_log(parsed.file_sha256)
    if existing_log is not None and existing_log.status == "imported":
        return ImportOutcome(
            file_sha256=parsed.file_sha256,
            status="imported",
            statement_ids=[],
            rows_parsed=total_rows,
            rows_inserted=0,
            rows_duplicate=total_rows,
            recon_statuses=[],
        )

    now_iso = utc_ts(datetime.now(UTC))
    statement_ids: list[str] = []
    recon_statuses: list[ReconStatus] = []
    rows_parsed = 0
    rows_inserted = 0
    rows_duplicate = 0

    with vault.write() as conn:
        repos = Repos(conn)
        accounts = repos.list_accounts(active_only=True)
        resolved_pairs: list[tuple[int, AccountRow]] = []

        for idx, stmt in enumerate(parsed.statements):
            acct = resolve_account(stmt.account_hint, accounts)
            if acct is None and auto_create_account:
                acct_class = account_class_for_type(stmt.account_hint.account_type)
                acct = repos.create_account(
                    NewAccount(
                        display_label=build_display_label(stmt.account_hint),
                        institution_key=stmt.account_hint.institution_key,
                        account_class=acct_class,
                        account_type=stmt.account_hint.account_type,
                        last4=stmt.account_hint.last4,
                        include_in_sts=acct_class == "asset",
                    )
                )
                accounts.append(acct)
            if acct is None:
                repos.upsert_ingestion_log(
                    NewIngestionLog(
                        file_sha256=parsed.file_sha256,
                        source_name_hint=meta.source_name_hint,
                        file_format=parsed.file_format,
                        parser_id=parsed.parser_id,
                        status="awaiting_account",
                        lifecycle="parsed",
                        rows_parsed=total_rows,
                    )
                )
                return ImportOutcome(
                    file_sha256=parsed.file_sha256,
                    status="awaiting_account",
                    statement_ids=[],
                    rows_parsed=total_rows,
                    rows_inserted=0,
                    rows_duplicate=0,
                    recon_statuses=[],
                )
            resolved_pairs.append((idx, acct))

        repos.upsert_ingestion_log(
            NewIngestionLog(
                file_sha256=parsed.file_sha256,
                source_name_hint=meta.source_name_hint,
                file_format=parsed.file_format,
                parser_id=parsed.parser_id,
                status="pending",
                lifecycle="parsed",
            )
        )

        if raw_bytes is not None:
            media_type = _MEDIA_TYPE_BY_FORMAT.get(parsed.file_format, "application/octet-stream")
            repos.put_statement_file(parsed.file_sha256, media_type, raw_bytes)

        for idx, acct in resolved_pairs:
            stmt = parsed.statements[idx]
            rows_parsed += len(stmt.rows)
            opening_cents = _resolve_opening_balance(
                repos,
                acct.account_id,
                stmt.period_start,
                stmt.opening_balance_cents,
            )
            recon_rows = tuple(
                ReconRow(
                    amount_cents=r.amount_cents,
                    post_date=r.post_date,
                    status=TxStatus(r.status),
                    kind_hint=KindHint(r.kind_hint),
                )
                for r in stmt.rows
            )
            recon_res = reconcile(
                StatementFacts(
                    account_class=AccountClass(acct.account_class),
                    account_type=AccountType(acct.account_type),
                    opening_cents=opening_cents,
                    closing_cents=stmt.closing_balance_cents,
                    rows=recon_rows,
                    summary=stmt.summary,
                )
            )
            recon_status: ReconStatus = recon_res.status.value
            recon_statuses.append(recon_status)

            created_stmt = repos.create_statement(
                NewStatement(
                    account_id=acct.account_id,
                    file_sha256=parsed.file_sha256,
                    period_start=stmt.period_start.isoformat(),
                    period_end=stmt.period_end.isoformat(),
                    opening_balance_cents=opening_cents,
                    closing_balance_cents=stmt.closing_balance_cents,
                    balance_source=stmt.balance_source,
                    recon_status=recon_status,
                    recon_expected_cents=recon_res.expected_cents,
                    recon_computed_cents=recon_res.computed_cents,
                    recon_delta_cents=recon_res.delta_cents,
                )
            )
            statement_ids.append(created_stmt.statement_id)

            masked_descs = [mask_card_numbers(r.raw_description) for r in stmt.rows]
            hash_descs = [normalize_for_hash(d) for d in masked_descs]
            occ_keys = [
                (acct.account_id, r.post_date, r.amount_cents, hdesc)
                for r, hdesc in zip(stmt.rows, hash_descs, strict=True)
            ]
            occ_indexes = assign_occurrence_indexes(occ_keys)

            new_txs: list[NewTransaction] = []
            acct_class = AccountClass(acct.account_class)
            for row, masked_desc, hdesc, occ_idx in zip(
                stmt.rows, masked_descs, hash_descs, occ_indexes, strict=True
            ):
                eff_tx_date = row.tx_date or row.post_date
                tx_status = TxStatus(row.status)
                dkey = dedupe_key(
                    account_id=acct.account_id,
                    fitid=row.fitid,
                    status=tx_status,
                    post_date=row.post_date,
                    tx_date=eff_tx_date,
                    amount_cents=row.amount_cents,
                    norm_desc=hdesc,
                    occurrence_index=occ_idx,
                )
                norm_merchant = normalize_merchant(masked_desc)
                is_transfer = detect_transfer_pattern(masked_desc)
                direction = classify_direction(
                    account_class=acct_class,
                    amount_cents=row.amount_cents,
                    kind_hint=KindHint(row.kind_hint),
                    is_transfer_candidate=is_transfer,
                )

                if direction is Direction.TRANSFER:
                    category_id = "internal_transfer"
                    cat_source = "transfer"
                    needs_review = False
                    transfer_status = "unmatched"
                    review_reason: str | None = None
                elif categorizer is not None:
                    category_id, cat_source, needs_review = categorizer(norm_merchant, masked_desc)
                    transfer_status = "n_a"
                    review_reason = "uncategorized" if needs_review else None
                else:
                    category_id = "uncategorized"
                    cat_source = "uncategorized"
                    needs_review = True
                    transfer_status = "n_a"
                    review_reason = "uncategorized"

                new_txs.append(
                    NewTransaction(
                        account_id=acct.account_id,
                        statement_id=created_stmt.statement_id,
                        status=row.status,
                        tx_date=eff_tx_date.isoformat(),
                        post_date=row.post_date.isoformat(),
                        raw_description=masked_desc,
                        normalized_merchant=norm_merchant,
                        amount_cents=row.amount_cents,
                        fitid=row.fitid,
                        dedupe_key=dkey,
                        occurrence_index=occ_idx,
                        category_id=category_id,
                        direction=direction.value,
                        transfer_status=transfer_status,
                        categorization_source=cat_source,
                        needs_review=needs_review,
                        review_reason=review_reason,
                    )
                )

            ins_count, dup_count = repos.insert_transactions(new_txs)
            rows_inserted += ins_count
            rows_duplicate += dup_count

            if recon_status == "mismatch":
                vault.append_audit(
                    conn,
                    "statement_mismatch",
                    subject_id=created_stmt.statement_id,
                    payload={"delta_cents": recon_res.delta_cents},
                )
            vault.append_audit(
                conn,
                "statement_imported",
                subject_id=created_stmt.statement_id,
                payload={"recon_status": recon_status, "rows_inserted": ins_count},
            )

        _reconcile_transfers_in_db(repos)

        repos.upsert_ingestion_log(
            NewIngestionLog(
                file_sha256=parsed.file_sha256,
                source_name_hint=meta.source_name_hint,
                file_format=parsed.file_format,
                parser_id=parsed.parser_id,
                status="imported",
                lifecycle="archived" if raw_bytes is not None else "imported",
                rows_parsed=rows_parsed,
                rows_inserted=rows_inserted,
                rows_duplicate=rows_duplicate,
                processed_at=now_iso,
            )
        )
        vault.append_audit(
            conn,
            "file_imported",
            subject_id=parsed.file_sha256,
            payload={
                "rows_parsed": rows_parsed,
                "rows_inserted": rows_inserted,
                "rows_duplicate": rows_duplicate,
                "statements": len(statement_ids),
            },
        )

    return ImportOutcome(
        file_sha256=parsed.file_sha256,
        status="imported",
        statement_ids=statement_ids,
        rows_parsed=rows_parsed,
        rows_inserted=rows_inserted,
        rows_duplicate=rows_duplicate,
        recon_statuses=recon_statuses,
    )


def scan_and_import_inbox(  # noqa: PLR0913
    vault: Vault,
    paths: PaydarPaths,
    *,
    profiles_dir: Path,
    mode: InboxMode = "retain",
    categorizer: CategorizerFn | None = None,
    auto_create_accounts: bool = False,
) -> list[ImportOutcome]:
    """Scan Inbox recursively, parse new statement files, reconcile, dedupe, and archive."""
    if not paths.inbox.exists():
        return []

    candidates = [
        p
        for p in sorted(paths.inbox.rglob("*"))
        if not p.is_dir() and not _is_hidden_relative(p, paths.inbox)
    ]

    outcomes: list[ImportOutcome] = []

    for file_path in candidates:
        if file_path.is_symlink():
            outcomes.append(
                ImportOutcome(
                    file_sha256="",
                    status="parse_failed",
                    statement_ids=[],
                    rows_parsed=0,
                    rows_inserted=0,
                    rows_duplicate=0,
                    recon_statuses=[],
                    error_code="symlink_refused",
                )
            )
            continue

        raw_bytes = file_path.read_bytes()
        file_sha256 = hashlib.sha256(raw_bytes).hexdigest()

        with vault.read() as conn:
            existing = Repos(conn).get_ingestion_log(file_sha256)
        if existing is not None and existing.status == "imported":
            continue

        stat = file_path.stat()
        meta = FileMeta(
            file_sha256=file_sha256,
            source_name_hint=file_path.name,
            size_bytes=stat.st_size,
            file_mtime=datetime.fromtimestamp(stat.st_mtime, tz=UTC),
            detected_at=datetime.now(tz=UTC),
        )

        parsed = parse_file(
            file_path,
            job_id=new_ulid(),
            expected_sha256=file_sha256,
            profiles_dir=profiles_dir,
        )

        if isinstance(parsed, ParseError):
            status, attention_reason = _error_to_status_and_reason(parsed.error_code)
            with vault.write() as conn:
                Repos(conn).upsert_ingestion_log(
                    NewIngestionLog(
                        file_sha256=file_sha256,
                        source_name_hint=file_path.name,
                        status=status,
                        lifecycle="needs_attention",
                        attention_reason=attention_reason,
                        error_code=parsed.error_code,
                    )
                )
                vault.append_audit(
                    conn,
                    "file_needs_attention",
                    subject_id=file_sha256,
                    payload={"error_code": parsed.error_code},
                )
            if mode == "absorb":
                _move_to_needs_attention(file_path, paths.needs_attention, parsed.error_code)
            log_event(
                _LOGGER,
                "ingest_needs_attention",
                level="warning",
                entity_id=file_sha256[:12],
                error_code=parsed.error_code,
            )
            outcomes.append(
                ImportOutcome(
                    file_sha256=file_sha256,
                    status=status,
                    statement_ids=[],
                    rows_parsed=0,
                    rows_inserted=0,
                    rows_duplicate=0,
                    recon_statuses=[],
                    error_code=parsed.error_code,
                )
            )
            continue

        outcome = import_parsed(
            vault,
            parsed,
            meta,
            auto_create_account=auto_create_accounts,
            categorizer=categorizer,
            raw_bytes=raw_bytes,
        )
        outcomes.append(outcome)

        if outcome.status == "imported" and mode == "absorb":
            with vault.read() as conn:
                archived = Repos(conn).get_statement_file(file_sha256)
            if archived is not None and hashlib.sha256(archived.content).hexdigest() == file_sha256:
                file_path.unlink()

        log_event(
            _LOGGER,
            "ingest_file_processed",
            entity_id=file_sha256[:12],
            status=outcome.status,
            count=outcome.rows_inserted,
        )

    return outcomes
