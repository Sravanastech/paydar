"""Tests for encrypted vault backup, restore drill, doctor diagnostics, and ops CLI."""

from __future__ import annotations

import hashlib
import json
import shutil
import stat
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from paydar.api.cli import main as cli_main
from paydar.crypto.envelope import KdfParams
from paydar.crypto.lockstate import VaultLocked
from paydar.ops.backup import MANIFEST_NAME, create_backup, restore_backup, verify_backup
from paydar.ops.doctor import run_doctor
from paydar.store.repos import NewAccount, NewIngestionLog, NewStatement, NewTransaction, Repos
from paydar.store.vault import Vault
from paydar_contracts.clock import FakeClock
from paydar_contracts.folder import KEYFILE_NAME, PaydarPaths

_FAST_KDF = KdfParams.TEST
_PASSPHRASE = "correct-horse-battery-staple!"  # noqa: S105


def _seed_vault_with_transactions(
    paths: PaydarPaths,
    clock: FakeClock,
) -> tuple[Vault, str]:
    vault, _ = Vault.init_new(paths, _PASSPHRASE, kdf=_FAST_KDF, clock=clock)
    vault.unlock(_PASSPHRASE)

    file_sha = hashlib.sha256(b"synthetic-statement-csv").hexdigest()
    with vault.write() as conn:
        repos = Repos(conn, clock=clock)
        acct = repos.create_account(
            NewAccount(
                display_label="Main Checking",
                institution_key="synthbank",
                account_class="asset",
                account_type="checking",
                last4="4242",
                include_in_sts=True,
            )
        )
        repos.upsert_ingestion_log(
            NewIngestionLog(
                file_sha256=file_sha,
                source_name_hint="synthbank-2026-11.csv",
                status="imported",
                lifecycle="retained",
                file_format="csv",
                parser_id="synthbank_checking_v1",
                rows_parsed=2,
                rows_inserted=2,
            )
        )
        stmt = repos.create_statement(
            NewStatement(
                account_id=acct.account_id,
                file_sha256=file_sha,
                period_start="2026-11-01",
                period_end="2026-11-30",
                opening_balance_cents=500_000,
                closing_balance_cents=741_500,
                balance_source="statement",
                recon_status="matched",
            )
        )
        inserted, dups = repos.insert_transactions(
            [
                NewTransaction(
                    account_id=acct.account_id,
                    statement_id=stmt.statement_id,
                    tx_date="2026-11-05",
                    post_date="2026-11-05",
                    raw_description="ACME CORP PAYROLL DIRECT DEP",
                    normalized_merchant="Acme Corp Payroll",
                    amount_cents=250_000,
                    dedupe_key="tx1",
                    direction="inflow",
                    category_id="income_paycheck",
                    needs_review=False,
                ),
                NewTransaction(
                    account_id=acct.account_id,
                    statement_id=stmt.statement_id,
                    tx_date="2026-11-08",
                    post_date="2026-11-09",
                    raw_description="TRADER JOES #123 SAN FRANCISCO",
                    normalized_merchant="Trader Joes",
                    amount_cents=-8_500,
                    dedupe_key="tx2",
                    direction="outflow",
                    category_id="groceries",
                    needs_review=False,
                ),
            ]
        )
        assert inserted == 2
        assert dups == 0
    return vault, acct.account_id


def test_backup_wipe_restore_unlock_drill(tmp_path: Path) -> None:
    clock = FakeClock(datetime(2026, 11, 25, 18, 30, 0, tzinfo=UTC))
    paths = PaydarPaths(tmp_path / "Paydar")
    vault, account_id = _seed_vault_with_transactions(paths, clock)

    try:
        backup_dir, manifest = create_backup(paths, vault, clock=clock)
        assert backup_dir.parent == paths.backups
        assert backup_dir.name == "paydar-backup-20261125T183000Z"
        assert stat.S_IMODE(backup_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE((backup_dir / manifest.db_filename).stat().st_mode) == 0o600
        assert stat.S_IMODE((backup_dir / KEYFILE_NAME).stat().st_mode) == 0o600

        # Manifest must contain no plaintext transaction details.
        manifest_text = (backup_dir / MANIFEST_NAME).read_text(encoding="utf-8")
        assert "TRADER JOES" not in manifest_text
        assert "ACME CORP" not in manifest_text
        assert "250000" not in manifest_text

        # Live vault received a backup_created audit event.
        with vault.read() as conn:
            event_types = [
                str(r["event_type"])
                for r in conn.execute("SELECT event_type FROM audit_events ORDER BY seq ASC")
            ]
        assert "backup_created" in event_types
        assert vault.verify_chain() == (True, None)
    finally:
        vault.lock()

    # Verify backup passes before wipe.
    verified = verify_backup(backup_dir)
    assert verified == manifest

    # Simulate total vault loss by wiping Vault/.
    shutil.rmtree(paths.vault_dir)
    assert not paths.vault_dir.exists()

    # Restore from backup into wiped location.
    restored_manifest = restore_backup(backup_dir, paths, passphrase=_PASSPHRASE)
    assert restored_manifest == manifest

    # Open, unlock, and verify transactions & audit chain are completely intact.
    restored_vault = Vault.open(paths, clock=clock)
    try:
        report = restored_vault.unlock(_PASSPHRASE)
        assert report.integrity_ok is True
        assert report.chain_ok is True
        assert restored_vault.verify_chain() == (True, None)

        with restored_vault.read() as conn:
            rows = conn.execute(
                "SELECT normalized_merchant, amount_cents FROM transactions "
                "WHERE account_id = ? ORDER BY tx_date ASC",
                (account_id,),
            ).fetchall()
        assert [(str(r["normalized_merchant"]), int(r["amount_cents"])) for r in rows] == [
            ("Acme Corp Payroll", 250_000),
            ("Trader Joes", -8_500),
        ]
    finally:
        restored_vault.lock()


def test_create_backup_requires_unlocked_vault(tmp_path: Path) -> None:
    clock = FakeClock()
    paths = PaydarPaths(tmp_path / "Paydar")
    vault, _ = Vault.init_new(paths, _PASSPHRASE, kdf=_FAST_KDF, clock=clock)

    with pytest.raises(VaultLocked):
        create_backup(paths, vault, clock=clock)


def test_tampered_backup_rejected_by_verify_and_restore(tmp_path: Path) -> None:
    clock = FakeClock()
    paths = PaydarPaths(tmp_path / "Paydar")
    vault, _ = _seed_vault_with_transactions(paths, clock)
    try:
        backup_dir, manifest = create_backup(paths, vault, clock=clock)
    finally:
        vault.lock()

    # Tamper 1 byte in the backed-up encrypted DB.
    db_file = backup_dir / manifest.db_filename
    data = bytearray(db_file.read_bytes())
    data[-1] ^= 0xFF
    db_file.write_bytes(bytes(data))

    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        verify_backup(backup_dir)

    restore_target = PaydarPaths(tmp_path / "Restored")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        restore_backup(backup_dir, restore_target, passphrase=_PASSPHRASE)
    assert not restore_target.vault_dir.exists()


def test_tampered_keyfile_and_missing_manifest_rejected(tmp_path: Path) -> None:
    clock = FakeClock()
    paths = PaydarPaths(tmp_path / "Paydar")
    vault, _ = _seed_vault_with_transactions(paths, clock)
    try:
        backup_dir, _ = create_backup(paths, vault, clock=clock)
    finally:
        vault.lock()

    kf = backup_dir / KEYFILE_NAME
    kf.write_text(kf.read_text(encoding="utf-8") + " ", encoding="utf-8")
    with pytest.raises(ValueError, match="keyfile SHA-256 mismatch"):
        verify_backup(backup_dir)

    (backup_dir / MANIFEST_NAME).unlink()
    with pytest.raises(ValueError, match="manifest not found"):
        verify_backup(backup_dir)


def test_restore_refuses_overwrite_unless_flag_set(tmp_path: Path) -> None:
    clock = FakeClock()
    paths = PaydarPaths(tmp_path / "Paydar")
    vault, _ = _seed_vault_with_transactions(paths, clock)
    try:
        backup_dir, manifest = create_backup(paths, vault, clock=clock)
    finally:
        vault.lock()

    with pytest.raises(FileExistsError):
        restore_backup(backup_dir, paths, passphrase=_PASSPHRASE, overwrite=False)

    restored = restore_backup(backup_dir, paths, passphrase=_PASSPHRASE, overwrite=True)
    assert restored == manifest


@pytest.mark.parametrize(
    "relative_root",
    [
        Path("Dropbox") / "Paydar",
        Path("OneDrive") / "Paydar",
        Path("Library") / "Mobile Documents" / "com~apple~CloudDocs" / "Paydar",
        Path("Google Drive") / "Paydar",
    ],
)
def test_doctor_fails_closed_on_synced_folders(tmp_path: Path, relative_root: Path) -> None:
    paths = PaydarPaths(tmp_path / relative_root)
    report = run_doctor(paths)
    assert report.ok is False
    synced = next(c for c in report.checks if c.name == "synced_folder")
    assert synced.status == "fail"


def test_doctor_passes_on_clean_initialized_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = PaydarPaths(tmp_path / "CleanPaydar")
    vault, _ = Vault.init_new(paths, _PASSPHRASE, kdf=_FAST_KDF)
    vault.lock()

    if sys.platform == "darwin":

        def _fake_run(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(
                args=["/usr/bin/fdesetup", "status"],
                returncode=0,
                stdout="FileVault is On.\n",
                stderr="",
            )

        monkeypatch.setattr(subprocess, "run", _fake_run)

    report = run_doctor(paths)
    assert report.ok is True
    by_name = {c.name: c for c in report.checks}
    assert by_name["synced_folder"].status == "pass"
    assert by_name["folder_permissions"].status == "pass"
    assert by_name["vault_files"].status == "pass"
    assert by_name["no_plaintext_db"].status == "pass"


def test_doctor_detects_plaintext_sqlite_db(tmp_path: Path) -> None:
    paths = PaydarPaths(tmp_path / "PlaintextTest")
    vault, _ = Vault.init_new(paths, _PASSPHRASE, kdf=_FAST_KDF)
    vault.lock()

    # Plant a plaintext SQLite file alongside vault.db.enc.
    paths.db_path.write_bytes(b"SQLite format 3\x00" + b"\x00" * 64)

    report = run_doctor(paths)
    assert report.ok is False
    plaintext_check = next(c for c in report.checks if c.name == "no_plaintext_db")
    assert plaintext_check.status == "fail"


def test_doctor_disk_encryption_filevault_off_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = PaydarPaths(tmp_path / "FvOff")
    paths.ensure_layout()
    monkeypatch.setattr(sys, "platform", "darwin")

    def _fake_run(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=["/usr/bin/fdesetup", "status"],
            returncode=0,
            stdout="FileVault is Off.\n",
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", _fake_run)
    report = run_doctor(paths)
    assert report.ok is False
    disk = next(c for c in report.checks if c.name == "disk_encryption")
    assert disk.status == "fail"


def test_cli_ops_commands_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "CliPaydar"
    paths = PaydarPaths(home)
    vault, _ = Vault.init_new(paths, _PASSPHRASE, kdf=_FAST_KDF)
    vault.lock()

    monkeypatch.setenv("PAYDAR_PASSPHRASE", _PASSPHRASE)
    if sys.platform == "darwin":

        def _fake_run(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(
                args=["/usr/bin/fdesetup", "status"],
                returncode=0,
                stdout="FileVault is On.\n",
                stderr="",
            )

        monkeypatch.setattr(subprocess, "run", _fake_run)

    # 1. paydar doctor
    assert cli_main(["doctor", "--home", str(home)]) == 0
    out = capsys.readouterr().out
    assert "[PASS] synced_folder:" in out

    # 2. paydar audit-verify
    assert cli_main(["audit-verify", "--home", str(home)]) == 0
    assert "Audit chain OK" in capsys.readouterr().out

    # 3. paydar backup --dest
    dest = tmp_path / "ExternalBackups"
    assert cli_main(["backup", "--home", str(home), "--dest", str(dest)]) == 0
    backup_out = capsys.readouterr().out
    assert "Created backup at" in backup_out
    backups = list(dest.glob("paydar-backup-*"))
    assert len(backups) == 1

    # Verify manifest is valid JSON
    manifest_raw = json.loads((backups[0] / MANIFEST_NAME).read_text(encoding="utf-8"))
    assert manifest_raw["vault_id"]

    # 4. paydar restore --overwrite
    assert cli_main(["restore", str(backups[0]), "--home", str(home), "--overwrite"]) == 0
    assert "Restored vault" in capsys.readouterr().out
