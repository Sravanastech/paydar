"""Encrypted vault backup creation, SHA-256 verification, and restore drill."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
from dataclasses import dataclass
from datetime import UTC
from pathlib import Path
from typing import Any

from paydar_contracts.clock import Clock, SystemClock, utc_ts
from paydar_contracts.folder import KEYFILE_NAME, VAULT_DB_NAME, VAULT_ENC_NAME, PaydarPaths

from paydar.crypto.lockstate import VaultLocked
from paydar.logs import log_event
from paydar.store.vault import GENESIS_HASH, Vault

_LOGGER = logging.getLogger("paydar.ops.backup")
MANIFEST_NAME = "manifest.json"
_ALLOWED_DB_NAMES = frozenset({VAULT_ENC_NAME, VAULT_DB_NAME})


@dataclass(frozen=True, slots=True)
class BackupManifest:
    """Integrity manifest describing an encrypted vault backup (never contains plaintext data)."""

    created_at: str
    vault_id: str
    db_filename: str
    db_sha256: str
    keyfile_sha256: str
    audit_seq: int
    audit_head_hash: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "created_at": self.created_at,
            "vault_id": self.vault_id,
            "db_filename": self.db_filename,
            "db_sha256": self.db_sha256,
            "keyfile_sha256": self.keyfile_sha256,
            "audit_seq": self.audit_seq,
            "audit_head_hash": self.audit_head_hash,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BackupManifest:
        try:
            created_at = data["created_at"]
            vault_id = data["vault_id"]
            db_filename = data["db_filename"]
            db_sha256 = data["db_sha256"]
            keyfile_sha256 = data["keyfile_sha256"]
            audit_seq = data["audit_seq"]
            audit_head_hash = data["audit_head_hash"]
        except KeyError as exc:
            msg = f"backup manifest missing required field: {exc.args[0]}"
            raise ValueError(msg) from exc

        if (
            not isinstance(created_at, str)
            or not isinstance(vault_id, str)
            or not isinstance(db_filename, str)
            or not isinstance(db_sha256, str)
            or not isinstance(keyfile_sha256, str)
            or isinstance(audit_seq, bool)
            or not isinstance(audit_seq, int)
            or not isinstance(audit_head_hash, str)
        ):
            msg = "backup manifest contains invalid field types"
            raise ValueError(msg)

        if db_filename not in _ALLOWED_DB_NAMES:
            msg = f"unexpected database filename in backup manifest: {db_filename}"
            raise ValueError(msg)

        return cls(
            created_at=created_at,
            vault_id=vault_id,
            db_filename=db_filename,
            db_sha256=db_sha256,
            keyfile_sha256=keyfile_sha256,
            audit_seq=audit_seq,
            audit_head_hash=audit_head_hash,
        )


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write_0600(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.{secrets.token_hex(6)}.tmp"
    fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _read_vault_id(keyfile_bytes: bytes) -> str:
    try:
        raw = json.loads(keyfile_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        msg = "failed to parse vault keyfile"
        raise ValueError(msg) from exc
    if not isinstance(raw, dict):
        msg = "vault keyfile root must be a JSON object"
        raise ValueError(msg)
    vault_id = raw.get("vault_id")
    if not isinstance(vault_id, str) or not vault_id:
        msg = "vault keyfile missing vault_id"
        raise ValueError(msg)
    return vault_id


def _select_db_source(paths: PaydarPaths) -> tuple[Path, str]:
    if paths.enc_db_path.exists():
        return paths.enc_db_path, VAULT_ENC_NAME
    if paths.db_path.exists():
        return paths.db_path, VAULT_DB_NAME
    msg = f"no encrypted vault database found in {paths.vault_dir}"
    raise FileNotFoundError(msg)


def create_backup(
    paths: PaydarPaths,
    vault: Vault,
    *,
    dest_dir: Path | None = None,
    clock: Clock | None = None,
) -> tuple[Path, BackupManifest]:
    """Create a timestamped, SHA-256-verified encrypted backup of the vault."""
    if not vault.is_unlocked:
        raise VaultLocked("vault must be unlocked before creating a backup")

    chain_ok, broken_seq = vault.verify_chain()
    if not chain_ok:
        msg = f"audit chain verification failed at seq {broken_seq}; refusing to back up"
        raise ValueError(msg)

    if not paths.keyfile_path.exists():
        msg = f"vault keyfile not found: {paths.keyfile_path}"
        raise FileNotFoundError(msg)

    db_src, db_filename = _select_db_source(paths)

    with vault.read() as conn:
        head = conn.execute(
            "SELECT seq, entry_hash FROM audit_events ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        audit_seq = int(head["seq"]) if head is not None else 0
        audit_head_hash = str(head["entry_hash"]) if head is not None else GENESIS_HASH

    db_bytes = db_src.read_bytes()
    keyfile_bytes = paths.keyfile_path.read_bytes()
    vault_id = _read_vault_id(keyfile_bytes)

    db_sha256 = _sha256_bytes(db_bytes)
    keyfile_sha256 = _sha256_bytes(keyfile_bytes)

    clk: Clock = clock or SystemClock()
    now = clk.now().astimezone(UTC)
    created_at = utc_ts(now)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")

    base_dir = dest_dir if dest_dir is not None else paths.backups
    base_dir.mkdir(parents=True, exist_ok=True)
    backup_dir = base_dir / f"paydar-backup-{stamp}"
    backup_dir.mkdir(parents=True, exist_ok=False)
    backup_dir.chmod(0o700)

    _atomic_write_0600(backup_dir / db_filename, db_bytes)
    _atomic_write_0600(backup_dir / KEYFILE_NAME, keyfile_bytes)

    manifest = BackupManifest(
        created_at=created_at,
        vault_id=vault_id,
        db_filename=db_filename,
        db_sha256=db_sha256,
        keyfile_sha256=keyfile_sha256,
        audit_seq=audit_seq,
        audit_head_hash=audit_head_hash,
    )
    manifest_bytes = (json.dumps(manifest.to_dict(), indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )
    _atomic_write_0600(backup_dir / MANIFEST_NAME, manifest_bytes)

    with vault.write() as conn:
        vault.append_audit(
            conn,
            "backup_created",
            subject_id=vault_id,
            payload={
                "backup_dir": backup_dir.name,
                "db_sha256": db_sha256,
                "keyfile_sha256": keyfile_sha256,
            },
        )

    log_event(
        _LOGGER,
        "backup_created",
        clock=clk,
        entity_id=vault_id,
        status="ok",
    )
    return backup_dir, manifest


def verify_backup(backup_dir: Path) -> BackupManifest:
    """Verify backup manifest and SHA-256 digests of the encrypted DB and keyfile."""
    manifest_path = backup_dir / MANIFEST_NAME
    if not manifest_path.is_file():
        msg = f"backup manifest not found: {manifest_path}"
        raise ValueError(msg)

    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        msg = f"failed to read or parse backup manifest: {manifest_path}"
        raise ValueError(msg) from exc

    if not isinstance(raw, dict):
        msg = "backup manifest root must be a JSON object"
        raise ValueError(msg)

    manifest = BackupManifest.from_dict(raw)

    db_path = backup_dir / manifest.db_filename
    keyfile_path = backup_dir / KEYFILE_NAME
    if not db_path.is_file():
        msg = f"backup database file missing: {db_path}"
        raise ValueError(msg)
    if not keyfile_path.is_file():
        msg = f"backup keyfile missing: {keyfile_path}"
        raise ValueError(msg)

    actual_db_sha = _sha256_bytes(db_path.read_bytes())
    if not hmac.compare_digest(actual_db_sha, manifest.db_sha256):
        msg = "backup database SHA-256 mismatch (corrupted or tampered)"
        raise ValueError(msg)

    actual_keyfile_sha = _sha256_bytes(keyfile_path.read_bytes())
    if not hmac.compare_digest(actual_keyfile_sha, manifest.keyfile_sha256):
        msg = "backup keyfile SHA-256 mismatch (corrupted or tampered)"
        raise ValueError(msg)

    return manifest


def restore_backup(
    backup_dir: Path,
    target_paths: PaydarPaths,
    *,
    passphrase: str,
    overwrite: bool = False,
) -> BackupManifest:
    """Verify a backup, restore files into target_paths, and prove decrypt + audit chain."""
    manifest = verify_backup(backup_dir)

    vault_exists = (
        target_paths.keyfile_path.exists()
        or target_paths.enc_db_path.exists()
        or target_paths.db_path.exists()
    )
    if vault_exists and not overwrite:
        msg = (
            f"target vault already exists in {target_paths.vault_dir}; "
            "pass overwrite=True to replace"
        )
        raise FileExistsError(msg)

    target_paths.ensure_layout()

    if overwrite:
        stale_db = (
            target_paths.db_path
            if manifest.db_filename == VAULT_ENC_NAME
            else target_paths.enc_db_path
        )
        stale_db.unlink(missing_ok=True)
        target_paths.state_path.unlink(missing_ok=True)

    db_bytes = (backup_dir / manifest.db_filename).read_bytes()
    keyfile_bytes = (backup_dir / KEYFILE_NAME).read_bytes()

    target_db_path = target_paths.vault_dir / manifest.db_filename
    _atomic_write_0600(target_db_path, db_bytes)
    _atomic_write_0600(target_paths.keyfile_path, keyfile_bytes)

    vault = Vault.open(target_paths)
    try:
        report = vault.unlock(passphrase)
        if not report.integrity_ok:
            msg = "restored vault failed SQLite integrity_check"
            raise ValueError(msg)
        chain_ok, broken_seq = vault.verify_chain()
        if not chain_ok:
            msg = f"restored vault audit chain verification failed at seq {broken_seq}"
            raise ValueError(msg)
    finally:
        vault.lock()

    log_event(
        _LOGGER,
        "backup_restored",
        entity_id=manifest.vault_id,
        status="ok",
    )
    return manifest
