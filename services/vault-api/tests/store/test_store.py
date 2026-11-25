"""Tests for encrypted Vault lifecycle, zero-plaintext persistence, Repos CRUD, and audit chain."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest
from paydar.crypto.envelope import InvalidPassphrase, KdfParams
from paydar.crypto.lockstate import VaultLocked
from paydar.store.repos import (
    NewAccount,
    NewCategorizationRule,
    NewIngestionLog,
    NewStatement,
    NewTransaction,
    Repos,
)
from paydar.store.vault import Vault
from paydar_contracts.categories import SEED_CATEGORIES
from paydar_contracts.clock import FakeClock
from paydar_contracts.folder import PaydarPaths


def _seed_sample_ledger(vault: Vault, clock: FakeClock) -> tuple[str, str]:
    """Write an account, statement, transaction, rule, budget, and audit event."""
    with vault.write() as conn:
        repos = Repos(conn, clock=clock)
        acct = repos.create_account(
            NewAccount(
                display_label="Primary Checking",
                institution_key="chase",
                account_class="asset",
                account_type="checking",
                last4="4242",
                owner_label="Rama",
            )
        )
        assert repos.find_account_by_hint("chase", "checking", "4242") == acct

        sha = "a" * 64
        log_row = repos.upsert_ingestion_log(
            NewIngestionLog(
                file_sha256=sha,
                source_name_hint="chase_nov.ofx",
                file_format="ofx",
                parser_id="ofx_v1",
                status="imported",
                lifecycle="imported",
                rows_parsed=2,
                rows_inserted=2,
            )
        )
        assert log_row.status == "imported"
        repos.put_statement_file(sha, "application/x-ofx", b"<OFX>sample-statement-bytes</OFX>")

        stmt = repos.create_statement(
            NewStatement(
                account_id=acct.account_id,
                file_sha256=sha,
                period_start="2026-11-01",
                period_end="2026-11-30",
                opening_balance_cents=100_000,
                closing_balance_cents=95_000,
                balance_source="statement",
            )
        )
        repos.update_statement_recon(
            stmt.statement_id,
            recon_status="reconciled",
            expected_cents=95_000,
            computed_cents=95_000,
            delta_cents=0,
        )

        tx1 = NewTransaction(
            account_id=acct.account_id,
            statement_id=stmt.statement_id,
            tx_date="2026-11-10",
            post_date="2026-11-11",
            raw_description="WHOLE FOODS MARKET #102",
            normalized_merchant="whole foods market",
            amount_cents=-5_000,
            dedupe_key="dedupe-1",
            direction="outflow",
            category_id="groceries",
            categorization_source="rule",
            needs_review=False,
        )
        inserted, dupes = repos.insert_transactions([tx1, tx1])
        assert (inserted, dupes) == (1, 1)

        rule = repos.create_rule(
            NewCategorizationRule(
                pattern="whole foods",
                match_type="contains",
                category_id="groceries",
                priority=10,
            )
        )
        repos.increment_rule_hit(rule.rule_id)
        assert repos.upsert_budget("groceries", 60_000).limit_cents == 60_000

        vault.append_audit(
            conn,
            "statement_imported",
            subject_id=stmt.statement_id,
            payload={"rows_inserted": 1},
        )
        return acct.account_id, sha


def test_vault_full_lifecycle_zero_plaintext_and_persistence(tmp_path: Path) -> None:
    paths = PaydarPaths(tmp_path / "paydar_home")
    clock = FakeClock()

    vault, _ = Vault.init_new(
        paths,
        "vault-passphrase-123",
        kdf=KdfParams.TEST,
        clock=clock,
    )
    assert vault.is_unlocked is False
    with pytest.raises(VaultLocked):
        with vault.read():
            pass

    with pytest.raises(InvalidPassphrase):
        vault.unlock("wrong-passphrase")

    report = vault.unlock("vault-passphrase-123")
    assert vault.is_unlocked is True
    assert (
        report.failures_before,
        report.chain_ok,
        report.integrity_ok,
        report.migrations_applied,
    ) == (
        1,
        True,
        True,
        [],
    )

    with vault.read() as conn:
        repos = Repos(conn, clock=clock)
        assert len(repos.list_categories()) == len(SEED_CATEGORIES)
        assert repos.get_category("groceries") is not None

    account_id, sha = _seed_sample_ledger(vault, clock)
    assert vault.verify_chain() == (True, None)

    # Lock and verify ZERO plaintext DB exists on disk
    vault.lock()
    assert vault.is_unlocked is False
    assert not paths.db_path.exists()
    assert paths.enc_db_path.exists()
    assert stat.S_IMODE(paths.enc_db_path.stat().st_mode) == 0o600

    enc_bytes = paths.enc_db_path.read_bytes()
    assert not any(
        needle in enc_bytes
        for needle in (b"SQLite format 3", b"WHOLE FOODS MARKET", b"Primary Checking")
    )

    # Reopen and unlock -> all data intact and audit chain valid
    reopened = Vault.open(paths, clock=clock)
    assert reopened.is_unlocked is False
    reopen_report = reopened.unlock("vault-passphrase-123")
    assert reopen_report.chain_ok is True
    assert reopen_report.integrity_ok is True
    assert reopened.verify_chain() == (True, None)

    with reopened.read() as conn:
        repos = Repos(conn, clock=clock)
        assert repos.get_account(account_id) is not None
        txs = repos.list_transactions(account_id=account_id)
        assert len(txs) == 1
        assert txs[0].raw_description == "WHOLE FOODS MARKET #102"
        assert repos.list_active_rules()[0].hit_count == 1
        saved_budget = repos.get_budget("groceries")
        assert saved_budget is not None
        assert saved_budget.limit_cents == 60_000
        saved_file = repos.get_statement_file(sha)
        assert saved_file is not None
        assert saved_file.content == b"<OFX>sample-statement-bytes</OFX>"
        assert [e.event_type for e in repos.list_audit_events()] == [
            "vault_init",
            "unlock",
            "statement_imported",
            "unlock",
        ]
    reopened.lock()


def test_vault_recovery_unlock(tmp_path: Path) -> None:
    paths = PaydarPaths(tmp_path / "vault_recovery")
    clock = FakeClock()

    vault, recovery_key = Vault.init_new(
        paths,
        "initial-pass-123",
        kdf=KdfParams.TEST,
        clock=clock,
    )
    assert vault.is_unlocked is False

    recovered = Vault.open(paths, clock=clock)
    rec_report = recovered.unlock_with_recovery(recovery_key)
    assert rec_report.chain_ok is True
    assert rec_report.integrity_ok is True
    recovered.lock()


def test_audit_chain_detects_tampering_and_idle_autolock(tmp_path: Path) -> None:
    paths = PaydarPaths(tmp_path / "vault_tamper")
    clock = FakeClock()

    vault, _ = Vault.init_new(
        paths,
        "pass-123",
        kdf=KdfParams.TEST,
        clock=clock,
        idle_lock_minutes=15,
    )
    vault.unlock("pass-123")
    assert vault.verify_chain() == (True, None)

    with vault.write() as conn:
        conn.execute("UPDATE audit_events SET payload_json = '{\"tampered\":true}' WHERE seq = 1")

    assert vault.verify_chain() == (False, 1)

    clock.advance(15 * 60)
    assert vault.is_unlocked is False
    with pytest.raises(VaultLocked):
        with vault.read():
            pass
