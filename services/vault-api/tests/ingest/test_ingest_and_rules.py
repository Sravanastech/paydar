"""End-to-end tests for categorization rules, account resolution, importer, and absorb lifecycle."""

from __future__ import annotations

import hashlib
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest
from paydar.categorize.rules import (
    SYSTEM_MERCHANT_RULES,
    categorize_and_learn,
    categorize_description,
)
from paydar.crypto.envelope import KdfParams
from paydar.ingest.absorb import scan_and_import_inbox
from paydar.ingest.accounts import account_class_for_type, resolve_account
from paydar.ingest.importer import import_parsed
from paydar.store.repos import (
    AccountRow,
    CategorizationRuleRow,
    NewAccount,
    NewIngestionLog,
    NewStatement,
    NewTransaction,
    Repos,
)
from paydar.store.vault import Vault
from paydar_contracts.categories import CONTAINER_IDS, LEAF_IDS
from paydar_contracts.folder import PaydarPaths
from paydar_contracts.parse import AccountHint, FileMeta
from paydar_parser.worker import parse_file

_REPO_ROOT = Path(__file__).resolve().parents[4]
_SYNTHETIC_DIR = _REPO_ROOT / "fixtures" / "synthetic"
_FAST_KDF = KdfParams(m_kib=8192, t=1, p=1)


def _new_unlocked_vault(tmp_path: Path) -> tuple[Vault, PaydarPaths]:
    paths = PaydarPaths(tmp_path / "paydar_home")
    vault, _ = Vault.init_new(paths, "test-passphrase-123", kdf=_FAST_KDF)
    vault.unlock("test-passphrase-123")
    return vault, paths


def _make_account(
    account_id: str,
    institution_key: str,
    account_type: str,
    last4: str | None = None,
    *,
    is_active: bool = True,
) -> AccountRow:
    return AccountRow(
        account_id=account_id,
        display_label=f"{institution_key} {account_type}",
        institution_key=institution_key,
        account_class=account_class_for_type(account_type),
        account_type=account_type,
        last4=last4,
        owner_label=None,
        include_in_sts=True,
        is_active=is_active,
        created_at="2026-07-01T00:00:00Z",
    )


def test_account_class_and_resolution_precedence() -> None:
    assert account_class_for_type("credit_card") == "liability"
    assert account_class_for_type("loan") == "liability"
    assert account_class_for_type("mortgage") == "liability"
    assert account_class_for_type("checking") == "asset"
    assert account_class_for_type("savings") == "asset"

    a1 = _make_account("a1", "synthbank", "checking", "6789")
    a2 = _make_account("a2", "synthcard", "credit_card", "1111")
    a3 = _make_account("a3", "chase", "credit_card", "2222", is_active=False)
    accounts = [a1, a2, a3]

    # 1) Exact (institution_key, account_type, last4)
    assert (
        resolve_account(
            AccountHint(institution_key="synthbank", account_type="checking", last4="6789"),
            accounts,
        )
        == a1
    )
    # 2) Unique active (account_type, last4) across institutions
    assert (
        resolve_account(
            AccountHint(institution_key="ofx", account_type="checking", last4="6789"), accounts
        )
        == a1
    )
    # Inactive account ignored
    assert (
        resolve_account(
            AccountHint(institution_key="chase", account_type="credit_card", last4="2222"), accounts
        )
        is None
    )
    # 3) Unique active (institution_key, account_type) when hint.last4 is None
    assert (
        resolve_account(
            AccountHint(institution_key="synthbank", account_type="checking", last4=None), accounts
        )
        == a1
    )
    # Ambiguous (institution_key, account_type) when last4 is None -> None
    a1_dup = _make_account("a4", "synthbank", "checking", "9999")
    assert (
        resolve_account(
            AccountHint(institution_key="synthbank", account_type="checking", last4=None),
            [a1, a1_dup],
        )
        is None
    )


def test_system_rules_are_valid_leaves_and_precedence() -> None:
    assert len(SYSTEM_MERCHANT_RULES) >= 35
    for _pattern, match_type, cat_id in SYSTEM_MERCHANT_RULES:
        assert match_type in ("contains", "prefix", "equals")
        assert cat_id in LEAF_IDS
        assert cat_id not in CONTAINER_IDS

    # System rule hit
    cat, source, needs_review, reason = categorize_description(
        "WHOLEFDS MKT #3911 AUSTIN TX",
        "WHOLEFDS MKT AUSTIN TX",
        [],
    )
    assert (cat, source, needs_review, reason) == ("groceries", "system_rule", False, None)

    # Active user rule overrides system rule; lower priority number wins
    low_prio = CategorizationRuleRow(
        rule_id="r1",
        pattern="WHOLEFDS",
        match_type="contains",
        category_id="shopping_lifestyle",
        source="user",
        priority=200,
        hit_count=0,
        is_active=True,
        created_at="2026-07-01T00:00:00Z",
    )
    high_prio = CategorizationRuleRow(
        rule_id="r2",
        pattern="WHOLEFDS",
        match_type="contains",
        category_id="restaurants_dining",
        source="user",
        priority=50,
        hit_count=0,
        is_active=True,
        created_at="2026-07-02T00:00:00Z",
    )
    inactive = CategorizationRuleRow(
        rule_id="r3",
        pattern="WHOLEFDS",
        match_type="contains",
        category_id="healthcare",
        source="user",
        priority=1,
        hit_count=0,
        is_active=False,
        created_at="2026-07-01T00:00:00Z",
    )
    assert categorize_description(
        "WHOLEFDS MKT #3911",
        "WHOLEFDS MKT",
        [low_prio, high_prio, inactive],
    ) == ("restaurants_dining", "rule", False, None)

    # Unmatched falls back to uncategorized
    assert categorize_description("MYSTERY SHOP LLC", "MYSTERY SHOP LLC", []) == (
        "uncategorized",
        "uncategorized",
        True,
        "uncategorized",
    )


def test_categorize_and_learn_rejects_containers_and_retroactively_categorizes(
    tmp_path: Path,
) -> None:
    vault, _ = _new_unlocked_vault(tmp_path)
    try:
        with vault.write() as conn:
            repos = Repos(conn)
            acct = repos.create_account(
                NewAccount(
                    display_label="Checking",
                    institution_key="synthbank",
                    account_class="asset",
                    account_type="checking",
                )
            )
            repos.upsert_ingestion_log(
                NewIngestionLog(file_sha256="a" * 64, source_name_hint="s.csv")
            )
            stmt = repos.create_statement(
                NewStatement(
                    account_id=acct.account_id,
                    file_sha256="a" * 64,
                    period_start="2026-07-01",
                    period_end="2026-07-31",
                )
            )
            tx1, _ = repos.insert_transaction(
                NewTransaction(
                    account_id=acct.account_id,
                    statement_id=stmt.statement_id,
                    tx_date="2026-07-05",
                    post_date="2026-07-05",
                    raw_description="ACME COFFEE ROASTERS #1",
                    normalized_merchant="ACME COFFEE ROASTERS",
                    amount_cents=-650,
                    dedupe_key="k1",
                    direction="outflow",
                    category_id="uncategorized",
                    needs_review=True,
                    review_reason="uncategorized",
                )
            )
            tx2, _ = repos.insert_transaction(
                NewTransaction(
                    account_id=acct.account_id,
                    statement_id=stmt.statement_id,
                    tx_date="2026-07-12",
                    post_date="2026-07-12",
                    raw_description="ACME COFFEE ROASTERS #2",
                    normalized_merchant="ACME COFFEE ROASTERS",
                    amount_cents=-725,
                    dedupe_key="k2",
                    direction="outflow",
                    category_id="uncategorized",
                    needs_review=True,
                    review_reason="uncategorized",
                )
            )
            tx3, _ = repos.insert_transaction(
                NewTransaction(
                    account_id=acct.account_id,
                    statement_id=stmt.statement_id,
                    tx_date="2026-07-15",
                    post_date="2026-07-15",
                    raw_description="UNRELATED VENDOR",
                    normalized_merchant="UNRELATED VENDOR",
                    amount_cents=-1500,
                    dedupe_key="k3",
                    direction="outflow",
                    category_id="uncategorized",
                    needs_review=True,
                    review_reason="uncategorized",
                )
            )
        assert tx1 is not None and tx2 is not None and tx3 is not None

        # Rejects container categories
        for container_id in ("travel", "entertainment", "investments"):
            with pytest.raises(ValueError, match="container"):
                categorize_and_learn(vault, tx1.tx_id, container_id)

        # Rejects unknown category
        with pytest.raises(ValueError, match="Unknown"):
            categorize_and_learn(vault, tx1.tx_id, "does_not_exist")

        rule_id, retro_count = categorize_and_learn(vault, tx1.tx_id, "restaurants_dining")
        assert rule_id is not None
        assert retro_count == 1

        with vault.read() as conn:
            repos = Repos(conn)
            u1 = repos.get_transaction(tx1.tx_id)
            u2 = repos.get_transaction(tx2.tx_id)
            u3 = repos.get_transaction(tx3.tx_id)
            assert u1 is not None and u1.category_id == "restaurants_dining"
            assert u1.categorization_source == "user"
            assert u1.needs_review is False

            assert u2 is not None and u2.category_id == "restaurants_dining"
            assert u2.categorization_source == "rule"
            assert u2.needs_review is False

            assert u3 is not None and u3.category_id == "uncategorized"

            rules = repos.list_active_rules()
            assert len(rules) == 1
            assert rules[0].rule_id == rule_id
            assert rules[0].pattern == "ACME COFFEE ROASTERS"
            assert rules[0].hit_count == 1

            events = repos.list_audit_events(limit=50)
            assert any(
                e.event_type == "tx_categorized" and e.subject_id == tx1.tx_id for e in events
            )
        assert vault.verify_chain() == (True, None)
    finally:
        vault.lock()


def test_import_all_synthetic_fixtures_and_idempotency(tmp_path: Path) -> None:
    vault, paths = _new_unlocked_vault(tmp_path)
    try:
        # Copy all synthetic OFX & CSV fixtures into Inbox preserving directory hints
        shutil.copytree(_SYNTHETIC_DIR / "synthbank", paths.inbox / "synthbank")
        shutil.copytree(_SYNTHETIC_DIR / "synthcard", paths.inbox / "synthcard")

        outcomes = scan_and_import_inbox(
            vault,
            paths,
            mode="retain",
            auto_create_account=True,
        )
        assert len(outcomes) == 11
        assert all(o.status == "imported" for o in outcomes)

        by_sha = {o.file_sha256: o for o in outcomes}

        broken_sha = hashlib.sha256(
            (_SYNTHETIC_DIR / "synthbank/checking/2026-09-broken.csv").read_bytes()
        ).hexdigest()
        assert by_sha[broken_sha].recon_statuses == ["mismatch"]
        assert by_sha[broken_sha].rows_parsed == 14

        july_csv_sha = hashlib.sha256(
            (_SYNTHETIC_DIR / "synthbank/checking/2026-07.csv").read_bytes()
        ).hexdigest()
        assert by_sha[july_csv_sha].recon_statuses == ["reconciled"]
        assert by_sha[july_csv_sha].rows_parsed == 16

        aug_cc_sha = hashlib.sha256(
            (_SYNTHETIC_DIR / "synthcard/credit_card/2026-08.ofx").read_bytes()
        ).hexdigest()
        assert by_sha[aug_cc_sha].recon_statuses == ["reconciled"]
        assert by_sha[aug_cc_sha].rows_parsed == 13

        with vault.read() as conn:
            repos = Repos(conn)
            txs_after_first = repos.list_transactions()
            assert len(txs_after_first) > 0
            matched_transfers = [t for t in txs_after_first if t.transfer_status == "matched"]
            assert len(matched_transfers) >= 2
            assert all(t.category_id == "internal_transfer" for t in matched_transfers)

            events = repos.list_audit_events(limit=200)
            assert any(e.event_type == "statement_mismatch" for e in events)
            assert any(e.event_type == "statement_imported" for e in events)

        # Re-run import on the exact same files -> 0 duplicate rows inserted
        second_outcomes = scan_and_import_inbox(
            vault,
            paths,
            mode="retain",
            auto_create_account=True,
        )
        assert len(second_outcomes) == 11
        assert all(o.rows_inserted == 0 for o in second_outcomes)

        with vault.read() as conn:
            txs_after_second = Repos(conn).list_transactions()
            assert len(txs_after_second) == len(txs_after_first)

        assert vault.verify_chain() == (True, None)
    finally:
        vault.lock()


def test_overlapping_ofx_adds_only_new_fitids(tmp_path: Path) -> None:
    vault, paths = _new_unlocked_vault(tmp_path)
    try:
        aug_src = _SYNTHETIC_DIR / "synthbank/checking/2026-08.ofx"
        overlap_src = _SYNTHETIC_DIR / "synthbank/checking/2026-08-15_2026-09-14-overlap.ofx"

        shutil.copy2(aug_src, paths.inbox / "01_2026-08.ofx")
        first = scan_and_import_inbox(vault, paths, mode="retain", auto_create_account=True)
        assert len(first) == 1
        assert first[0].rows_parsed == 15
        assert first[0].rows_inserted == 15

        shutil.copy2(overlap_src, paths.inbox / "02_overlap.ofx")
        second = scan_and_import_inbox(vault, paths, mode="retain", auto_create_account=True)
        overlap_sha = hashlib.sha256(overlap_src.read_bytes()).hexdigest()
        overlap_outcome = next(o for o in second if o.file_sha256 == overlap_sha)

        assert overlap_outcome.rows_parsed == 18
        assert overlap_outcome.rows_duplicate > 0
        assert overlap_outcome.rows_inserted > 0
        assert overlap_outcome.rows_inserted + overlap_outcome.rows_duplicate == 18

        with vault.read() as conn:
            txs = Repos(conn).list_transactions()
            assert len(txs) == 15 + overlap_outcome.rows_inserted
            fitids = [t.fitid for t in txs if t.fitid is not None]
            assert len(fitids) == len(set(fitids))
    finally:
        vault.lock()


def test_import_awaiting_account_when_auto_create_disabled(tmp_path: Path) -> None:
    vault, paths = _new_unlocked_vault(tmp_path)
    try:
        csv_path = paths.inbox / "synthbank_2026-07.csv"
        shutil.copy2(_SYNTHETIC_DIR / "synthbank/checking/2026-07.csv", csv_path)
        sha = hashlib.sha256(csv_path.read_bytes()).hexdigest()
        parsed = parse_file(csv_path, job_id="job-await", expected_sha256=sha)
        assert not isinstance(parsed, type(None))
        assert hasattr(parsed, "statements")

        now = datetime.now(tz=UTC)
        meta = FileMeta(
            file_sha256=sha,
            source_name_hint=csv_path.name,
            size_bytes=csv_path.stat().st_size,
            file_mtime=now,
            detected_at=now,
        )
        outcome = import_parsed(vault, parsed, meta, auto_create_account=False)
        assert outcome.status == "awaiting_account"
        assert outcome.rows_inserted == 0
    finally:
        vault.lock()


def test_absorb_mode_archives_verifies_deletes_and_routes_needs_attention(tmp_path: Path) -> None:
    vault, paths = _new_unlocked_vault(tmp_path)
    try:
        good_dst = paths.inbox / "synthbank_2026-07.csv"
        broken_dst = paths.inbox / "synthbank_2026-09-broken.csv"
        enc_pdf = paths.inbox / "protected_statement.pdf"
        shutil.copy2(_SYNTHETIC_DIR / "synthbank/checking/2026-07.csv", good_dst)
        shutil.copy2(_SYNTHETIC_DIR / "synthbank/checking/2026-09-broken.csv", broken_dst)
        enc_pdf.write_bytes(b"%PDF-1.7\n1 0 obj\n<< /Encrypt 2 0 R >>\nendobj\n%%EOF\n")

        # Ignored files in Inbox
        (paths.inbox / ".hidden.csv").write_text(
            "Date,Description,Amount,Balance\n", encoding="utf-8"
        )
        (paths.inbox / "README.md").write_text("# Drop statements here\n", encoding="utf-8")
        (paths.inbox / "partial.csv.part").write_text("partial", encoding="utf-8")
        symlink_path = paths.inbox / "link.csv"
        symlink_path.symlink_to(good_dst)

        good_sha = hashlib.sha256(good_dst.read_bytes()).hexdigest()
        good_bytes = good_dst.read_bytes()
        enc_sha = hashlib.sha256(enc_pdf.read_bytes()).hexdigest()

        outcomes = scan_and_import_inbox(
            vault,
            paths,
            mode="absorb",
            auto_create_account=True,
        )
        assert len(outcomes) == 3

        # Clean reconciled CSV archived in statement_files and deleted from Inbox
        assert not good_dst.exists()
        with vault.read() as conn:
            repos = Repos(conn)
            archived = repos.get_statement_file(good_sha)
            assert archived is not None and archived.content == good_bytes
            assert hashlib.sha256(archived.content).hexdigest() == good_sha

            log_good = repos.get_ingestion_log(good_sha)
            assert log_good is not None and log_good.lifecycle == "deleted"

            log_enc = repos.get_ingestion_log(enc_sha)
            assert log_enc is not None
            assert (log_enc.status, log_enc.lifecycle) == ("needs_password", "needs_attention")

            event_types = {e.event_type for e in repos.list_audit_events(limit=100)}
            assert {"file_archived", "file_deleted"} <= event_types

        # Broken CSV and encrypted PDF moved to Needs Attention with digit-free README
        assert not broken_dst.exists() and not enc_pdf.exists()
        for fname in ("synthbank_2026-09-broken.csv", "protected_statement.pdf"):
            readme = paths.needs_attention / f"{fname}.README.txt"
            assert (paths.needs_attention / fname).exists() and readme.exists()
            readme_text = readme.read_text(encoding="utf-8")
            assert re.search(r"\d", readme_text) is None
            assert "synthbank" not in readme_text.lower()

        # Ignored files untouched
        assert all(
            (paths.inbox / name).exists()
            for name in (".hidden.csv", "README.md", "partial.csv.part")
        )
        assert symlink_path.is_symlink()
        assert vault.verify_chain() == (True, None)
    finally:
        vault.lock()


def test_needs_attention_never_overwrites_same_name(tmp_path: Path) -> None:
    from paydar.ingest.importer import _move_to_needs_attention  # noqa: PLC0415

    target = tmp_path / "na"
    for content in (b"first", b"second"):
        src = tmp_path / "stmt.pdf"
        src.write_bytes(content)
        _move_to_needs_attention(src, target, "unsupported_format")
    pdfs = sorted(p.read_bytes() for p in target.glob("*.pdf"))
    assert pdfs == [b"first", b"second"]


def test_brokerage_activity_is_classified_without_review() -> None:
    cases = {
        "ALPHABET INC CAP STK CL A 02079K305 You Bought": "internal_transfer",
        "APPLE INC You Sold": "internal_transfer",
        "REINVESTMENT FIDELITY GOVERNMENT MONEY MARKET": "internal_transfer",
        "DIVIDEND RECEIVED VANGUARD TOTAL STOCK MKT": "inv_dividends_interest",
        "Dividend EXMP": "inv_dividends_interest",
        "LONG-TERM CAP GAIN EXAMPLE FUND": "inv_dividends_interest",
        "Margin interest": "fees_interest",
    }
    for text, expected in cases.items():
        category, source, needs_review, _ = categorize_description(text, text)
        assert (category, source, needs_review) == (expected, "system_rule", False), text
