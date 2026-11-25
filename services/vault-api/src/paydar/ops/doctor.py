"""Environment and vault safety checks (`paydar doctor`)."""

from __future__ import annotations

import stat
import subprocess
import sys
from dataclasses import dataclass
from typing import Literal

from paydar_contracts.folder import PaydarPaths

_SQLITE_MAGIC = b"SQLite format 3\x00"
_SYNCED_FOLDER_MARKERS: tuple[tuple[str, str], ...] = (
    ("mobile documents", "iCloud Drive"),
    ("com~apple~clouddocs", "iCloud Drive"),
    ("icloud drive", "iCloud Drive"),
    ("onedrive", "OneDrive"),
    ("dropbox", "Dropbox"),
    ("google drive", "Google Drive"),
    ("googledrive", "Google Drive"),
)


@dataclass(frozen=True, slots=True)
class DoctorCheck:
    """Single diagnostic check result."""

    name: str
    status: Literal["pass", "warn", "fail"]
    detail: str


@dataclass(frozen=True, slots=True)
class DoctorReport:
    """Aggregated doctor report; `ok` is True iff zero checks have status 'fail'."""

    ok: bool
    checks: tuple[DoctorCheck, ...]


def _check_synced_folder(paths: PaydarPaths) -> DoctorCheck:
    lower_parts = [part.lower() for part in paths.root.parts]
    lower_full = str(paths.root).lower()
    for needle, label in _SYNCED_FOLDER_MARKERS:
        if any(needle in part for part in lower_parts) or needle in lower_full:
            return DoctorCheck(
                name="synced_folder",
                status="fail",
                detail=f"PAYDAR_HOME is inside a cloud-synced folder ({label}): {paths.root}",
            )
    return DoctorCheck(
        name="synced_folder",
        status="pass",
        detail=f"PAYDAR_HOME is not inside a known cloud-synced folder: {paths.root}",
    )


def _check_folder_permissions(paths: PaydarPaths) -> DoctorCheck:
    if not paths.vault_dir.exists():
        return DoctorCheck(
            name="folder_permissions",
            status="warn",
            detail=f"Vault directory does not exist yet: {paths.vault_dir}",
        )
    mode = stat.S_IMODE(paths.vault_dir.stat().st_mode)
    if mode & 0o077 == 0:
        return DoctorCheck(
            name="folder_permissions",
            status="pass",
            detail=f"Vault directory permissions are restrictive ({oct(mode)})",
        )
    return DoctorCheck(
        name="folder_permissions",
        status="warn",
        detail=(f"Vault directory permissions are too open ({oct(mode)}); recommended chmod 700"),
    )


def _check_vault_files(paths: PaydarPaths) -> DoctorCheck:
    has_keyfile = paths.keyfile_path.is_file()
    has_db = paths.enc_db_path.is_file() or paths.db_path.is_file()
    if has_keyfile and has_db:
        db_name = paths.enc_db_path.name if paths.enc_db_path.is_file() else paths.db_path.name
        return DoctorCheck(
            name="vault_files",
            status="pass",
            detail=f"Vault initialized ({paths.keyfile_path.name} and {db_name} present)",
        )
    return DoctorCheck(
        name="vault_files",
        status="warn",
        detail=f"Vault not yet initialized in {paths.vault_dir}",
    )


def _check_no_plaintext_db(paths: PaydarPaths) -> DoctorCheck:
    if paths.db_path.is_file():
        try:
            with paths.db_path.open("rb") as handle:
                header = handle.read(len(_SQLITE_MAGIC))
        except OSError as exc:
            return DoctorCheck(
                name="no_plaintext_db",
                status="warn",
                detail=f"Could not inspect {paths.db_path}: {exc}",
            )
        if header == _SQLITE_MAGIC:
            context = (
                " while encrypted vault.db.enc is in use" if paths.enc_db_path.is_file() else ""
            )
            return DoctorCheck(
                name="no_plaintext_db",
                status="fail",
                detail=f"Unencrypted SQLite database detected at {paths.db_path}{context}",
            )
    return DoctorCheck(
        name="no_plaintext_db",
        status="pass",
        detail="No plaintext SQLite database detected in Vault directory",
    )


def _check_disk_encryption() -> DoctorCheck:
    if sys.platform != "darwin":
        return DoctorCheck(
            name="disk_encryption",
            status="warn",
            detail="Automated disk encryption check is macOS-only; verify full-disk encryption manually",
        )
    try:
        proc = subprocess.run(
            ["/usr/bin/fdesetup", "status"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return DoctorCheck(
            name="disk_encryption",
            status="warn",
            detail=f"Could not run fdesetup status: {exc}",
        )

    output = f"{proc.stdout}\n{proc.stderr}".strip()
    if "FileVault is On" in output:
        return DoctorCheck(
            name="disk_encryption",
            status="pass",
            detail="FileVault full-disk encryption is On",
        )
    if "FileVault is Off" in output:
        return DoctorCheck(
            name="disk_encryption",
            status="fail",
            detail="FileVault full-disk encryption is Off",
        )
    return DoctorCheck(
        name="disk_encryption",
        status="warn",
        detail=f"Unable to determine FileVault status ({output or f'exit {proc.returncode}'})",
    )


def run_doctor(paths: PaydarPaths) -> DoctorReport:
    """Run all Paydar environment and vault security checks."""
    checks = (
        _check_synced_folder(paths),
        _check_folder_permissions(paths),
        _check_vault_files(paths),
        _check_no_plaintext_db(paths),
        _check_disk_encryption(),
    )
    ok = all(check.status != "fail" for check in checks)
    return DoctorReport(ok=ok, checks=checks)
