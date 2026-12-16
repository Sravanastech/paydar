"""Guessed account types and missing card numbers must ask the owner, not auto-create."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

from paydar.crypto.envelope import KdfParams
from paydar.ingest.accounts import resolve_account
from paydar.ingest.importer import import_parsed
from paydar.store.repos import NewAccount, Repos
from paydar.store.vault import Vault
from paydar_contracts.folder import PaydarPaths
from paydar_contracts.parse import (
    AccountHint,
    FileMeta,
    ParsedRow,
    ParsedStatement,
    ParseResult,
)

_FAST_KDF = KdfParams(m_kib=8192, t=1, p=1)


def _vault(tmp_path: Path) -> Vault:
    vault, _ = Vault.init_new(PaydarPaths(tmp_path / "home"), "test-passphrase-123", kdf=_FAST_KDF)
    vault.unlock("test-passphrase-123")
    return vault


def _parsed(hint: AccountHint, sha: str) -> tuple[ParseResult, FileMeta]:
    stmt = ParsedStatement(
        account_hint=hint,
        period_start=date(2026, 11, 1),
        period_end=date(2026, 11, 30),
        rows=[ParsedRow(post_date=date(2026, 11, 5), amount_cents=-1000, raw_description="SHOP")],
    )
    now = datetime.now(tz=UTC)
    meta = FileMeta(
        file_sha256=sha, source_name_hint="s.pdf", size_bytes=1, file_mtime=now, detected_at=now
    )
    parsed = ParseResult(
        job_id="j", file_sha256=sha, parser_id="pdf_v1", file_format="pdf", statements=[stmt]
    )
    return parsed, meta


def _add(vault: Vault, inst: str, atype: str, last4: str | None) -> None:
    with vault.write() as conn:
        Repos(conn).create_account(
            NewAccount(
                display_label=f"{inst} {atype} {last4}",
                institution_key=inst,
                account_class="liability" if atype == "credit_card" else "asset",
                account_type=atype,
                last4=last4,
            )
        )


def _accounts(vault: Vault) -> list:
    with vault.read() as conn:
        return Repos(conn).list_accounts(active_only=True)


def test_guessed_type_never_auto_creates(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    try:
        hint = AccountHint(
            institution_key="pdf_generic", account_type="checking", type_source="default"
        )
        parsed, meta = _parsed(hint, "1" * 64)
        outcome = import_parsed(vault, parsed, meta, auto_create_account=True)
        assert outcome.status == "awaiting_account"
        assert _accounts(vault) == []
    finally:
        vault.lock()


def test_detected_type_still_auto_creates(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    try:
        hint = AccountHint(institution_key="sofi", account_type="checking")
        parsed, meta = _parsed(hint, "2" * 64)
        outcome = import_parsed(vault, parsed, meta, auto_create_account=True)
        assert outcome.status == "imported"
        assert len(_accounts(vault)) == 1
    finally:
        vault.lock()


def test_missing_last4_with_several_cards_asks_instead_of_merging(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    try:
        _add(vault, "chase", "credit_card", "1111")
        _add(vault, "chase", "credit_card", "2222")
        hint = AccountHint(institution_key="chase", account_type="credit_card", last4=None)
        parsed, meta = _parsed(hint, "3" * 64)
        outcome = import_parsed(vault, parsed, meta, auto_create_account=True)
        assert outcome.status == "awaiting_account"
        assert len(_accounts(vault)) == 2
    finally:
        vault.lock()


def test_guessed_type_reuses_the_only_account_at_a_known_bank(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    try:
        _add(vault, "examplebank", "savings", None)
        hint = AccountHint(
            institution_key="examplebank", account_type="checking", type_source="default"
        )
        acct = resolve_account(hint, _accounts(vault))
        assert acct is not None
        assert acct.account_type == "savings"
    finally:
        vault.lock()


def test_guessed_type_at_unknown_bank_is_never_matched_by_institution(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    try:
        _add(vault, "pdf_generic", "savings", None)
        hint = AccountHint(
            institution_key="pdf_generic", account_type="checking", type_source="default"
        )
        assert resolve_account(hint, _accounts(vault)) is None
    finally:
        vault.lock()


def test_guessed_type_never_lands_in_a_card_or_loan(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    try:
        _add(vault, "chase", "credit_card", "1111")
        hint = AccountHint(institution_key="chase", account_type="checking", type_source="default")
        assert resolve_account(hint, _accounts(vault)) is None
        parsed, meta = _parsed(hint, "4" * 64)
        assert import_parsed(vault, parsed, meta, auto_create_account=True).status == (
            "awaiting_account"
        )
    finally:
        vault.lock()


def test_owner_pick_wins_over_paydar_guess(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    try:
        _add(vault, "examplebank", "savings", None)
        _add(vault, "otherbank", "checking", None)
        picked = next(a for a in _accounts(vault) if a.institution_key == "otherbank")
        hint = AccountHint(
            institution_key="examplebank", account_type="checking", type_source="default"
        )
        parsed, meta = _parsed(hint, "5" * 64)
        outcome = import_parsed(vault, parsed, meta, force_account_id=picked.account_id)
        assert outcome.status == "imported"
        with vault.read() as conn:
            stmts = conn.execute("SELECT account_id FROM statements").fetchall()
        assert [r[0] for r in stmts] == [picked.account_id]
    finally:
        vault.lock()


def test_printed_account_number_beats_the_pick(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    try:
        _add(vault, "chase", "credit_card", "1111")
        _add(vault, "chase", "credit_card", "2222")
        accts = {a.last4: a for a in _accounts(vault)}
        hint = AccountHint(institution_key="chase", account_type="credit_card", last4="2222")
        parsed, meta = _parsed(hint, "6" * 64)
        import_parsed(vault, parsed, meta, force_account_id=accts["1111"].account_id)
        with vault.read() as conn:
            stmts = conn.execute("SELECT account_id FROM statements").fetchall()
        assert [r[0] for r in stmts] == [accts["2222"].account_id]
    finally:
        vault.lock()


def test_guessed_type_with_printed_number_finds_owner_account_of_another_type(
    tmp_path: Path,
) -> None:
    vault = _vault(tmp_path)
    try:
        _add(vault, "examplebank", "savings", "9876")
        hint = AccountHint(
            institution_key="examplebank",
            account_type="checking",
            last4="9876",
            type_source="default",
        )
        acct = resolve_account(hint, _accounts(vault))
        assert acct is not None and acct.account_type == "savings"
        _add(vault, "examplebank", "credit_card", "5555")
        card_hint = AccountHint(
            institution_key="examplebank",
            account_type="checking",
            last4="5555",
            type_source="default",
        )
        assert resolve_account(card_hint, _accounts(vault)) is None  # never across class
    finally:
        vault.lock()


def test_an_account_whose_type_the_owner_corrected_still_matches_by_number(
    tmp_path: Path,
) -> None:
    vault = _vault(tmp_path)
    try:
        _add(vault, "fidelity", "brokerage", "1234")  # was read as checking, then corrected
        hint = AccountHint(institution_key="fidelity", account_type="checking", last4="1234")
        acct = resolve_account(hint, _accounts(vault))
        assert acct is not None
        assert acct.account_type == "brokerage"
        card = AccountHint(institution_key="fidelity", account_type="credit_card", last4="1234")
        assert resolve_account(card, _accounts(vault)) is None  # never across sides
    finally:
        vault.lock()
