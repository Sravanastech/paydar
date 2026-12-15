"""Inbox scanner and absorb/retain file lifecycle orchestration."""

from __future__ import annotations

import dataclasses
import hashlib
import logging
import shutil
from datetime import UTC, datetime
from pathlib import Path

from paydar_contracts.clock import utc_ts
from paydar_contracts.folder import PaydarPaths
from paydar_contracts.ids import new_job_id
from paydar_contracts.parse import (
    AttentionReason,
    FileMeta,
    ImportOutcome,
    InboxMode,
    IngestStatus,
    ParseError,
    ParseErrorCode,
    ParseResult,
)
from paydar_parser.worker import parse_file

from paydar.ingest.importer import import_parsed, unique_dest_path
from paydar.logs import log_event
from paydar.store.repos import NewIngestionLog, Repos
from paydar.store.vault import Vault

_LOGGER = logging.getLogger("paydar.absorb")
_CHUNK_SIZE = 65_536
_IGNORED_SUFFIXES: frozenset[str] = frozenset({".part", ".crdownload", ".tmp", ".md"})

_MEDIA_TYPES: dict[str, str] = {
    ".ofx": "application/x-ofx",
    ".qfx": "application/x-ofx",
    ".qbo": "application/x-ofx",
    ".csv": "text/csv",
    ".pdf": "application/pdf",
}

_ATTENTION_README_BODY: dict[AttentionReason, str] = {
    "needs_password": (
        "This statement file could not be imported because it is password-protected.\n"
        "Please remove the password or export an unencrypted statement and place it back "
        "in the Inbox folder.\n"
    ),
    "unknown_institution": (
        "This statement file could not be matched to a supported format or parser.\n"
        "Please export an OFX, QFX, or supported CSV statement and place it in the Inbox folder.\n"
    ),
    "recon_mismatch": (
        "This statement file was imported with a balance reconciliation mismatch.\n"
        "Please review the statement balances and transactions in Paydar before archiving "
        "or removing this file.\n"
    ),
    "parse_failed": (
        "This statement file could not be parsed cleanly.\n"
        "Please verify the file is intact and place a fresh export in the Inbox folder.\n"
    ),
}


def _should_skip_inbox_path(path: Path, inbox_root: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return True
    rel = path.relative_to(inbox_root)
    if any(part.startswith(".") for part in rel.parts):
        return True
    if path.name.upper().startswith("README"):
        return True
    return path.suffix.lower() in _IGNORED_SUFFIXES


def sha256_of(path: Path) -> str:
    """SHA-256 of a file, read in chunks."""
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_CHUNK_SIZE)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def statement_files(root: Path) -> list[Path]:
    """Every file under ``root`` that a scan would consider, in a stable order."""
    if not root.exists():
        return []
    return [p for p in sorted(root.rglob("*")) if not _should_skip_inbox_path(p, root)]


def files_by_sha(
    root: Path, wanted: set[str], *, folders: set[str] | None = None
) -> dict[str, Path]:
    """Find the files under ``root`` whose SHA-256 is in ``wanted`` (first copy wins).

    ``folders`` limits the search to those top-level folders. Stops once all are found.
    """
    found: dict[str, Path] = {}
    if not wanted:
        return found
    for path in statement_files(root):
        if folders is not None and top_folder(path, root) not in folders:
            continue
        sha = sha256_of(path)
        if sha in wanted and sha not in found:
            found[sha] = path
            if len(found) == len(wanted):
                break
    return found


def top_folder(path: Path, root: Path) -> str:
    """The first folder under ``root`` holding ``path``; ``""`` for a loose file."""
    rel = path.relative_to(root)
    return rel.parts[0] if len(rel.parts) > 1 else ""


def file_meta(path: Path, sha256: str, *, name_hint: str | None = None) -> FileMeta:
    """FileMeta for a file on disk, detected now."""
    stat = path.stat()
    return FileMeta(
        file_sha256=sha256,
        source_name_hint=name_hint or path.name,
        size_bytes=stat.st_size,
        file_mtime=datetime.fromtimestamp(stat.st_mtime, tz=UTC),
        detected_at=datetime.now(tz=UTC),
    )


def _media_type_for_path(path: Path) -> str:
    return _MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream")


def _map_parse_error(code: ParseErrorCode) -> tuple[IngestStatus, AttentionReason]:
    if code == "needs_password":
        return "needs_password", "needs_password"
    if code in ("no_parser", "unsupported_type"):
        return "no_parser", "unknown_institution"
    if code in ("oversize", "rejected_limits"):
        return "rejected_limits", "parse_failed"
    return "parse_failed", "parse_failed"


def _move_to_needs_attention(
    src: Path,
    paths: PaydarPaths,
    reason: AttentionReason,
) -> Path:
    paths.needs_attention.mkdir(parents=True, exist_ok=True)
    dest = unique_dest_path(paths.needs_attention, src.name)
    shutil.move(str(src), str(dest))
    readme_path = dest.with_name(f"{dest.name}.README.txt")
    readme_path.write_text(_ATTENTION_README_BODY[reason], encoding="utf-8")
    return dest


def _archive_and_delete(
    vault: Vault,
    src: Path,
    *,
    meta: FileMeta,
    parsed: ParseResult,
    outcome: ImportOutcome,
) -> None:
    _archive_and_delete_log(
        vault,
        src,
        NewIngestionLog(
            file_sha256=meta.file_sha256,
            source_name_hint=meta.source_name_hint,
            file_format=parsed.file_format,
            parser_id=parsed.parser_id,
            status="imported",
            lifecycle="archived",
            rows_parsed=outcome.rows_parsed,
            rows_inserted=outcome.rows_inserted,
            rows_duplicate=outcome.rows_duplicate,
        ),
    )


def _archive_and_delete_log(vault: Vault, src: Path, base: NewIngestionLog) -> None:
    """Store ``src`` in the vault (SHA-256 verified), then delete it from the Inbox."""
    file_sha256 = base.file_sha256
    raw_bytes = src.read_bytes()
    media_type = _media_type_for_path(src)

    with vault.write() as conn:
        repos = Repos(conn)
        repos.put_statement_file(file_sha256, media_type, raw_bytes)
        stored = repos.get_statement_file(file_sha256)
        if stored is None or hashlib.sha256(stored.content).hexdigest() != file_sha256:
            msg = "Archived statement SHA-256 verification failed"
            raise RuntimeError(msg)

        repos.upsert_ingestion_log(
            dataclasses.replace(
                base, lifecycle="archived", processed_at=utc_ts(datetime.now(tz=UTC))
            )
        )
        vault.append_audit(
            conn,
            "file_archived",
            subject_id=file_sha256,
            payload={"media_type": media_type},
        )

    src.unlink()

    with vault.write() as conn:
        repos = Repos(conn)
        repos.upsert_ingestion_log(
            dataclasses.replace(
                base, lifecycle="deleted", processed_at=utc_ts(datetime.now(tz=UTC))
            )
        )
        vault.append_audit(
            conn,
            "file_deleted",
            subject_id=file_sha256,
            payload={"lifecycle": "deleted"},
        )


def finish_resolved_absorb_file(vault: Vault, paths: PaydarPaths, file_sha256: str) -> None:
    """After a holder review resolves, give an absorb-mode file the normal absorb lifecycle.

    Archived and deleted when every statement from it reconciled; moved to Needs Attention
    on a mismatch; left alone while any statement of the file is still parked.
    """
    if not paths.inbox.exists():
        return
    with vault.read() as conn:
        repos = Repos(conn)
        log = repos.get_ingestion_log(file_sha256)
        statuses = [s.recon_status for s in repos.list_statements() if s.file_sha256 == file_sha256]
    if log is None or log.status != "imported" or not statuses:
        return
    src = files_by_sha(paths.inbox, {file_sha256}).get(file_sha256)
    if src is None:
        return
    base = NewIngestionLog(
        file_sha256=file_sha256,
        source_name_hint=log.source_name_hint,
        file_format=log.file_format,
        parser_id=log.parser_id,
        status="imported",
        lifecycle=log.lifecycle,
        rows_parsed=log.rows_parsed,
        rows_inserted=log.rows_inserted,
        rows_duplicate=log.rows_duplicate,
    )
    if "mismatch" in statuses:
        _move_to_needs_attention(src, paths, "recon_mismatch")
        with vault.write() as conn:
            Repos(conn).upsert_ingestion_log(
                dataclasses.replace(
                    base,
                    lifecycle="needs_attention",
                    attention_reason="recon_mismatch",
                    processed_at=utc_ts(datetime.now(tz=UTC)),
                )
            )
    elif all(status == "reconciled" for status in statuses):
        _archive_and_delete_log(vault, src, base)


def _record_parse_error(
    vault: Vault,
    *,
    meta: FileMeta,
    error: ParseError,
) -> tuple[ImportOutcome, AttentionReason]:
    status, attention_reason = _map_parse_error(error.error_code)
    with vault.write() as conn:
        repos = Repos(conn)
        repos.upsert_ingestion_log(
            NewIngestionLog(
                file_sha256=meta.file_sha256,
                source_name_hint=meta.source_name_hint,
                status=status,
                lifecycle="needs_attention",
                attention_reason=attention_reason,
                error_code=error.error_code,
                processed_at=utc_ts(datetime.now(tz=UTC)),
            )
        )
        vault.append_audit(
            conn,
            "file_needs_attention",
            subject_id=meta.file_sha256,
            payload={
                "attention_reason": attention_reason,
                "error_code": error.error_code,
            },
        )

    log_event(
        _LOGGER,
        "inbox_parse_failed",
        level="warning",
        entity_id=meta.file_sha256,
        error_code=error.error_code,
    )
    outcome = ImportOutcome(
        file_sha256=meta.file_sha256,
        status=status,
        statement_ids=[],
        rows_parsed=0,
        rows_inserted=0,
        rows_duplicate=0,
        recon_statuses=[],
        error_code=error.error_code,
    )
    return outcome, attention_reason


def scan_and_import_inbox(
    vault: Vault,
    paths: PaydarPaths,
    *,
    mode: InboxMode = "retain",
    profiles_dir: Path | None = None,
    auto_create_account: bool = False,
) -> list[ImportOutcome]:
    """Scan ``paths.inbox``, parse and import statements, and apply absorb/retain lifecycle."""
    if not paths.inbox.exists():
        return []

    candidates = statement_files(paths.inbox)

    outcomes: list[ImportOutcome] = []
    for path in candidates:
        file_sha256 = sha256_of(path)
        meta = file_meta(path, file_sha256)

        parsed = parse_file(
            path,
            job_id=new_job_id(),
            expected_sha256=file_sha256,
            profiles_dir=profiles_dir,
        )

        if isinstance(parsed, ParseError):
            err_outcome, attention_reason = _record_parse_error(
                vault,
                meta=meta,
                error=parsed,
            )
            if mode == "absorb":
                _move_to_needs_attention(path, paths, attention_reason)
            outcomes.append(err_outcome)
            continue

        outcome = import_parsed(
            vault,
            parsed,
            meta,
            auto_create_account=auto_create_account,
            inbox_mode=mode,
        )
        outcomes.append(outcome)

        if mode != "absorb":
            continue

        if "mismatch" in outcome.recon_statuses:
            _move_to_needs_attention(path, paths, "recon_mismatch")
            with vault.write() as conn:
                Repos(conn).upsert_ingestion_log(
                    NewIngestionLog(
                        file_sha256=file_sha256,
                        source_name_hint=meta.source_name_hint,
                        file_format=parsed.file_format,
                        parser_id=parsed.parser_id,
                        status=outcome.status,
                        lifecycle="needs_attention",
                        attention_reason="recon_mismatch",
                        rows_parsed=outcome.rows_parsed,
                        rows_inserted=outcome.rows_inserted,
                        rows_duplicate=outcome.rows_duplicate,
                        processed_at=utc_ts(datetime.now(tz=UTC)),
                    )
                )
        elif (
            outcome.status == "imported"
            and outcome.recon_statuses
            and all(status == "reconciled" for status in outcome.recon_statuses)
        ):
            _archive_and_delete(
                vault,
                path,
                meta=meta,
                parsed=parsed,
                outcome=outcome,
            )

    return outcomes
