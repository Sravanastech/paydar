"""Inbox scanner and absorb/retain file lifecycle orchestration."""

from __future__ import annotations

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

from paydar.ingest.importer import import_parsed
from paydar.logs import log_event
from paydar.store.repos import NewIngestionLog, Repos
from paydar.store.vault import Vault

_LOGGER = logging.getLogger("paydar.absorb")
_CHUNK_SIZE = 65_536
_IGNORED_SUFFIXES: frozenset[str] = frozenset({".part", ".crdownload", ".tmp", ".md"})

_MEDIA_TYPES: dict[str, str] = {
    ".ofx": "application/x-ofx",
    ".qfx": "application/x-ofx",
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


def _streaming_sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_CHUNK_SIZE)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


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


def _unique_dest_path(target_dir: Path, filename: str) -> Path:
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
    src: Path,
    paths: PaydarPaths,
    reason: AttentionReason,
) -> Path:
    paths.needs_attention.mkdir(parents=True, exist_ok=True)
    dest = _unique_dest_path(paths.needs_attention, src.name)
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
    file_sha256 = meta.file_sha256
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
            NewIngestionLog(
                file_sha256=file_sha256,
                source_name_hint=meta.source_name_hint,
                file_format=parsed.file_format,
                parser_id=parsed.parser_id,
                status="imported",
                lifecycle="archived",
                rows_parsed=outcome.rows_parsed,
                rows_inserted=outcome.rows_inserted,
                rows_duplicate=outcome.rows_duplicate,
                processed_at=utc_ts(datetime.now(tz=UTC)),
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
            NewIngestionLog(
                file_sha256=file_sha256,
                source_name_hint=meta.source_name_hint,
                file_format=parsed.file_format,
                parser_id=parsed.parser_id,
                status="imported",
                lifecycle="deleted",
                rows_parsed=outcome.rows_parsed,
                rows_inserted=outcome.rows_inserted,
                rows_duplicate=outcome.rows_duplicate,
                processed_at=utc_ts(datetime.now(tz=UTC)),
            )
        )
        vault.append_audit(
            conn,
            "file_deleted",
            subject_id=file_sha256,
            payload={"lifecycle": "deleted"},
        )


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

    candidates = [
        p for p in sorted(paths.inbox.rglob("*")) if not _should_skip_inbox_path(p, paths.inbox)
    ]

    outcomes: list[ImportOutcome] = []
    for path in candidates:
        file_sha256 = _streaming_sha256(path)
        stat = path.stat()
        meta = FileMeta(
            file_sha256=file_sha256,
            source_name_hint=path.name,
            size_bytes=stat.st_size,
            file_mtime=datetime.fromtimestamp(stat.st_mtime, tz=UTC),
            detected_at=datetime.now(tz=UTC),
        )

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
