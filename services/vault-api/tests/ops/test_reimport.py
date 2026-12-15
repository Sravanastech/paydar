"""Re-import keeps the owner's review work and re-pairs transfers."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path

import pytest
from paydar.api import cli
from paydar.categorize.rules import apply_correction_and_learn
from paydar.crypto.envelope import KdfParams
from paydar.ingest.absorb import file_meta, scan_and_import_inbox
from paydar.ingest.importer import import_parsed
from paydar.ops import reimport as reimport_mod
from paydar.ops.reimport import ReimportBlocked, plan_reimport, run_reimport
from paydar.store.repos import NewAccount, NewIngestionLog, Repos
from paydar.store.vault import Vault
from paydar_contracts.folder import PaydarPaths
from paydar_contracts.ids import new_job_id
from paydar_parser.worker import parse_file
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas


def _pdf(lines: list[str]) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    y = 750
    c.setFont("Helvetica", 10)
    for line in lines:
        c.drawString(50, y, line)
        y -= 16
    c.showPage()
    c.save()
    return buf.getvalue()


_CHECKING = [
    "SynthBank Checking Statement",
    "Account Number: XXXX-4821",
    "Statement Period: 07/01/2026 - 07/31/2026",
    "Opening Balance: $1,000.00",
    "Closing Balance: $1,150.00",
    "07/05/2026 ACME PAYROLL $500.00",
    "07/09/2026 CORNER GROCER -$50.00",
    "07/20/2026 ONLINE TRANSFER TO CARD -$300.00",
]
_CARD = [
    "SynthCard Credit Card Statement",
    "Card ending in 7777",
    "Statement Period: 07/01/2026 - 07/31/2026",
    "Previous Balance: $300.00",
    "New Balance: $0.00",
    "07/21/2026 PAYMENT THANK YOU -$300.00",
]


def _setup(tmp_path: Path) -> tuple[Vault, PaydarPaths]:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    for folder, lines in (("Bank", _CHECKING), ("Card", _CARD)):
        (paths.inbox / folder).mkdir()
        (paths.inbox / folder / "jul.pdf").write_bytes(_pdf(lines))
    vault, _ = Vault.init_new(paths, "test-passphrase-123", kdf=KdfParams(m_kib=8192, t=1, p=1))
    vault.unlock("test-passphrase-123")
    scan_and_import_inbox(vault, paths, auto_create_account=True)
    return vault, paths


def _tx(vault: Vault, merchant_word: str) -> dict:
    with vault.read() as conn:
        rows = [t for t in Repos(conn).list_transactions() if merchant_word in t.raw_description]
    assert len(rows) == 1, rows
    return (
        rows[0].__dict__
        if hasattr(rows[0], "__dict__")
        else {f: getattr(rows[0], f) for f in rows[0].__slots__}
    )


def test_reimport_keeps_review_note_and_tag(tmp_path: Path) -> None:
    vault, paths = _setup(tmp_path)
    try:
        grocer = _tx(vault, "GROCER")
        apply_correction_and_learn(vault, grocer["tx_id"], "groceries", create_rule=False)
        with vault.write() as conn:
            repos = Repos(conn)
            tag = repos.create_tag("family")
            conn.execute(
                "INSERT INTO transaction_tags (tx_id, tag_id) VALUES (?, ?)",
                (grocer["tx_id"], tag.tag_id),
            )
            conn.execute(
                "UPDATE transactions SET note = 'weekly shop' WHERE tx_id = ?", (grocer["tx_id"],)
            )

        plan = plan_reimport(paths, vault, None)
        assert len(plan.file_ids) == 2 and plan.owner_annotations == 1
        with vault.read() as conn:
            before = len(Repos(conn).list_transactions())

        result = run_reimport(paths, vault, None)
        assert result.files == 2
        assert result.annotations_restored == 1 and result.annotations_unmatched == []

        after = _tx(vault, "GROCER")
        assert after["tx_id"] != grocer["tx_id"]  # really re-imported
        assert after["category_id"] == "groceries"
        assert after["categorization_source"] == "user"
        assert after["needs_review"] in (False, 0)
        assert after["note"] == "weekly shop"
        with vault.read() as conn:
            assert len(Repos(conn).list_transactions()) == before
            tagged = conn.execute(
                "SELECT COUNT(*) FROM transaction_tags WHERE tx_id = ?", (after["tx_id"],)
            ).fetchone()[0]
        assert tagged == 1
        ok, _ = vault.verify_chain()
        assert ok
    finally:
        vault.lock()


def test_reimport_one_folder_repairs_transfer_pair(tmp_path: Path) -> None:
    vault, paths = _setup(tmp_path)
    try:
        assert _tx(vault, "TRANSFER TO CARD")["transfer_status"] == "matched"
        run_reimport(paths, vault, {"Bank"})
        bank = _tx(vault, "TRANSFER TO CARD")
        card = _tx(vault, "PAYMENT THANK YOU")
        assert bank["transfer_status"] == "matched" and card["transfer_status"] == "matched"
        assert bank["matched_tx_id"] == card["tx_id"]
        assert card["matched_tx_id"] == bank["tx_id"]
    finally:
        vault.lock()


def test_plan_changes_nothing(tmp_path: Path) -> None:
    vault, paths = _setup(tmp_path)
    try:
        with vault.read() as conn:
            ids_before = sorted(t.tx_id for t in Repos(conn).list_transactions())
        plan = plan_reimport(paths, vault, {"Card"})
        assert plan.folders == {"Card": 1} and plan.transactions == 1
        with vault.read() as conn:
            assert sorted(t.tx_id for t in Repos(conn).list_transactions()) == ids_before
    finally:
        vault.lock()


def test_cli_reimport_backs_up_and_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    vault, paths = _setup(tmp_path)
    vault.lock()
    monkeypatch.setattr(cli, "_get_passphrase", lambda **_: "test-passphrase-123")
    monkeypatch.setattr(cli, "_server_running", lambda port: False)
    code = cli.main(["--home", str(paths.root), "reimport", "--yes"])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "Backup created" in out and "Audit chain OK" in out
    assert "Reviews to redo:       0" in out
    assert any(paths.backups.iterdir())


def _state(vault: Vault) -> tuple[list[tuple[object, ...]], list[str]]:
    with vault.read() as conn:
        txs = conn.execute(
            "SELECT post_date, amount_cents, category_id, categorization_source, note "
            "FROM transactions ORDER BY post_date, amount_cents"
        ).fetchall()
        logs = sorted(r[0] for r in conn.execute("SELECT status FROM ingestion_log"))
    return [tuple(t) for t in txs], logs


def test_crash_midway_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault, paths = _setup(tmp_path)
    try:
        grocer = _tx(vault, "GROCER")
        apply_correction_and_learn(vault, grocer["tx_id"], "groceries", create_rule=False)
        before = _state(vault)
        real = reimport_mod.import_parsed_in
        calls = {"n": 0}

        def boom(*args: object, **kwargs: object) -> object:
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("disk full")
            return real(*args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(reimport_mod, "import_parsed_in", boom)
        with pytest.raises(RuntimeError):
            run_reimport(paths, vault, None)
        assert _state(vault) == before
        ok, _ = vault.verify_chain()
        assert ok
    finally:
        vault.lock()


def test_blocked_file_rolls_back_everything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, paths = _setup(tmp_path)
    try:
        before = _state(vault)
        real = reimport_mod.import_parsed_in

        def parks(*args: object, **kwargs: object) -> object:
            out = real(*args, **kwargs)  # type: ignore[arg-type]
            return out.model_copy(update={"status": "holder_review"})

        monkeypatch.setattr(reimport_mod, "import_parsed_in", parks)
        with pytest.raises(ReimportBlocked) as blocked:
            run_reimport(paths, vault, None)
        assert sorted(f for f, _ in blocked.value.problems) == ["Bank", "Card"]
        assert _state(vault) == before
    finally:
        vault.lock()


_MYSTERY = [
    "Example Mutual Statement",
    "Statement Period: 08/01/2026 - 08/31/2026",
    "Opening Balance: $100.00",
    "Closing Balance: $90.00",
    "08/05/2026 COFFEE SHOP -$10.00",
]


def test_hand_placed_file_goes_back_to_the_owners_account(tmp_path: Path) -> None:
    vault, paths = _setup(tmp_path)
    try:
        (paths.inbox / "Mystery").mkdir()
        (paths.inbox / "Mystery" / "aug.pdf").write_bytes(_pdf(_MYSTERY))
        outcomes = scan_and_import_inbox(vault, paths, auto_create_account=True)
        parked = [o for o in outcomes if o.status == "awaiting_account"]
        assert len(parked) == 1
        with vault.write() as conn:
            picked = Repos(conn).create_account(
                NewAccount(
                    display_label="Mutual Savings",
                    institution_key="examplemutual",
                    account_class="asset",
                    account_type="savings",
                )
            )

        path = paths.inbox / "Mystery" / "aug.pdf"
        sha = parked[0].file_sha256
        parsed = parse_file(path, job_id=new_job_id(), expected_sha256=sha)
        assert (
            import_parsed(
                vault, parsed, file_meta(path, sha), force_account_id=picked.account_id
            ).status
            == "imported"
        )
        coffee = _tx(vault, "COFFEE")
        with vault.write() as conn:
            conn.execute(
                "UPDATE transactions SET note = 'keep me' WHERE tx_id = ?", (coffee["tx_id"],)
            )

        result = run_reimport(paths, vault, None)
        assert result.files == 3 and result.annotations_unmatched == []
        after = _tx(vault, "COFFEE")
        assert after["note"] == "keep me"
        with vault.read() as conn:
            acct = conn.execute(
                "SELECT s.account_id, a.is_active FROM statements s JOIN accounts a "
                "ON a.account_id = s.account_id WHERE s.statement_id = ?",
                (after["statement_id"],),
            ).fetchone()
        assert tuple(acct) == (picked.account_id, 1)
    finally:
        vault.lock()


def test_notes_stay_on_their_own_rows_when_merchant_reads_change(tmp_path: Path) -> None:
    vault, paths = _setup(tmp_path)
    try:
        grocer, payroll = _tx(vault, "GROCER"), _tx(vault, "PAYROLL")
        with vault.write() as conn:
            # Simulate an older parser that read both merchants differently.
            conn.execute("UPDATE transactions SET normalized_merchant = 'STALE'")
            conn.execute(
                "UPDATE transactions SET note = 'shop' WHERE tx_id = ?", (grocer["tx_id"],)
            )
            conn.execute(
                "UPDATE transactions SET note = 'salary', is_reimbursable = 1 WHERE tx_id = ?",
                (payroll["tx_id"],),
            )
            conn.execute(
                "INSERT INTO transaction_splits (split_id, tx_id, category_id, amount_cents, note) "
                "VALUES ('s1', ?, 'groceries', -5000, 'half')",
                (grocer["tx_id"],),
            )
        result = run_reimport(paths, vault, None)
        assert result.annotations_restored == 2 and result.annotations_unmatched == []
        g, p = _tx(vault, "GROCER"), _tx(vault, "PAYROLL")
        assert g["note"] == "shop" and p["note"] == "salary"
        assert p["is_reimbursable"] in (True, 1) and g["is_reimbursable"] in (False, 0)
        with vault.read() as conn:
            splits = conn.execute(
                "SELECT category_id, amount_cents, note FROM transaction_splits WHERE tx_id = ?",
                (g["tx_id"],),
            ).fetchall()
        assert [tuple(r) for r in splits] == [("groceries", -5000, "half")]
    finally:
        vault.lock()


def test_merged_card_is_split_by_newly_read_card_number(tmp_path: Path) -> None:
    vault, paths = _setup(tmp_path)
    try:
        pay = _tx(vault, "PAYMENT THANK YOU")
        with vault.write() as conn:
            # An older parser read no card number: the card sat in a number-less account.
            old = conn.execute(
                "SELECT account_id FROM statements WHERE statement_id = ?", (pay["statement_id"],)
            ).fetchone()[0]
            conn.execute("UPDATE accounts SET last4 = NULL WHERE account_id = ?", (old,))
            conn.execute("UPDATE transactions SET note = 'paid' WHERE tx_id = ?", (pay["tx_id"],))
        result = run_reimport(paths, vault, {"Card"})
        assert result.accounts_deactivated == 1
        after = _tx(vault, "PAYMENT THANK YOU")
        assert after["note"] == "paid"
        with vault.read() as conn:
            new_acct = conn.execute(
                "SELECT a.account_id, a.last4 FROM statements s JOIN accounts a "
                "ON a.account_id = s.account_id WHERE s.statement_id = ?",
                (after["statement_id"],),
            ).fetchone()
            old_active = conn.execute(
                "SELECT is_active FROM accounts WHERE account_id = ?", (old,)
            ).fetchone()[0]
        assert new_acct[0] != old and new_acct[1] == "7777" and old_active == 0
    finally:
        vault.lock()


def test_cli_reimport_refuses_while_the_app_is_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    vault, paths = _setup(tmp_path)
    vault.lock()
    monkeypatch.setattr(cli, "_server_running", lambda port: True)
    monkeypatch.setattr(cli, "_get_passphrase", lambda **_: pytest.fail("must not unlock"))
    assert cli.main(["reimport", "--yes", "--home", str(paths.root)]) == 2
    assert "Close it first" in capsys.readouterr().err


def _statement_account(vault: Vault, merchant_word: str) -> tuple[str, int]:
    tx = _tx(vault, merchant_word)
    with vault.read() as conn:
        row = conn.execute(
            "SELECT a.account_id, a.is_active FROM statements s JOIN accounts a "
            "ON a.account_id = s.account_id WHERE s.statement_id = ?",
            (tx["statement_id"],),
        ).fetchone()
    return row[0], row[1]


def test_closed_account_keeps_its_history_closed(tmp_path: Path) -> None:
    vault, paths = _setup(tmp_path)
    try:
        old, _ = _statement_account(vault, "GROCER")
        with vault.write() as conn:
            conn.execute("UPDATE accounts SET is_active = 0 WHERE account_id = ?", (old,))
        result = run_reimport(paths, vault, {"Bank"})
        assert _statement_account(vault, "GROCER") == (old, 0)
        assert result.accounts_deactivated == 0  # it was closed already
        with vault.read() as conn:
            dupes = conn.execute(
                "SELECT COUNT(*) FROM accounts WHERE last4 = '4821' AND is_active = 1"
            ).fetchone()[0]
        assert dupes == 0
    finally:
        vault.lock()


_SOFI = [
    "SoFi Bank Statement",
    "Statement Period: 09/01/2026 - 09/30/2026",
    "Opening Balance: $100.00",
    "Closing Balance: $90.00",
    "09/05/2026 TEA HOUSE -$10.00",
]


def test_owner_placement_wins_even_when_paydar_could_place_it(tmp_path: Path) -> None:
    vault, paths = _setup(tmp_path)
    try:
        with vault.write() as conn:
            mine = Repos(conn).create_account(
                NewAccount(
                    display_label="Household",
                    institution_key="mybank",
                    account_class="asset",
                    account_type="checking",
                )
            )
        (paths.inbox / "Tea").mkdir()
        path = paths.inbox / "Tea" / "sep.pdf"
        path.write_bytes(_pdf(_SOFI))
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        parsed = parse_file(path, job_id=new_job_id(), expected_sha256=sha)
        import_parsed(vault, parsed, file_meta(path, sha), force_account_id=mine.account_id)
        with vault.write() as conn:  # what the assign route records
            vault.append_audit(
                conn,
                "file_account_assigned",
                subject_id=sha,
                payload={"account_id": mine.account_id},
            )
        run_reimport(paths, vault, {"Tea"})
        assert _statement_account(vault, "TEA HOUSE") == (mine.account_id, 1)
        with vault.read() as conn:
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM accounts WHERE institution_key = 'sofi'"
                ).fetchone()[0]
                == 0
            )
    finally:
        vault.lock()


def test_unpaired_transfer_partner_is_marked_and_counted(tmp_path: Path) -> None:
    vault, paths = _setup(tmp_path)
    try:
        card = _tx(vault, "PAYMENT THANK YOU")
        with vault.write() as conn:  # the card side no longer matches the bank's amount
            conn.execute(
                "UPDATE transactions SET amount_cents = -29900 WHERE tx_id = ?", (card["tx_id"],)
            )
        result = run_reimport(paths, vault, {"Bank"})
        assert result.transfers_unpaired == 1
        assert _tx(vault, "PAYMENT THANK YOU")["transfer_status"] == "unmatched"
    finally:
        vault.lock()


def test_leftover_reimport_pending_file_is_picked_up(tmp_path: Path) -> None:
    vault, paths = _setup(tmp_path)
    try:
        bank_sha = hashlib.sha256((paths.inbox / "Bank" / "jul.pdf").read_bytes()).hexdigest()
        with vault.write() as conn:  # what an interrupted older run left behind
            reimport_mod._remove_file(conn, vault, bank_sha)
        assert plan_reimport(paths, vault, None).folders == {"Bank": 1, "Card": 1}
        result = run_reimport(paths, vault, None)
        assert result.files == 2
        assert _tx(vault, "GROCER")["amount_cents"] == -5000
    finally:
        vault.lock()


def test_file_that_would_wait_for_an_account_blocks_the_run(tmp_path: Path) -> None:
    vault, paths = _setup(tmp_path)
    try:
        (paths.inbox / "Mystery").mkdir()
        path = paths.inbox / "Mystery" / "aug.pdf"
        path.write_bytes(_pdf(_MYSTERY))
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        with vault.write() as conn:  # pending, no account to return to
            Repos(conn).upsert_ingestion_log(
                NewIngestionLog(
                    file_sha256=sha, source_name_hint="aug.pdf", status="reimport_pending"
                )
            )
        before = _state(vault)
        with pytest.raises(ReimportBlocked) as blocked:
            run_reimport(paths, vault, None)
        assert blocked.value.problems == [("Mystery", "awaiting_account")]
        assert _state(vault) == before
    finally:
        vault.lock()


def test_cli_unreadable_file_is_left_alone_and_exits_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    vault, paths = _setup(tmp_path)
    (paths.inbox / "Broken").mkdir()
    junk = paths.inbox / "Broken" / "x.pdf"
    junk.write_bytes(b"%PDF-1.4 not really a pdf")
    sha = hashlib.sha256(junk.read_bytes()).hexdigest()
    with vault.write() as conn:
        Repos(conn).upsert_ingestion_log(
            NewIngestionLog(file_sha256=sha, source_name_hint="x.pdf", status="imported")
        )
    vault.lock()
    monkeypatch.setattr(cli, "_get_passphrase", lambda **_: "test-passphrase-123")
    monkeypatch.setattr(cli, "_server_running", lambda port: False)
    assert cli.main(["reimport", "--yes", "--home", str(paths.root)]) == 2
    assert "left as they were: 1" in capsys.readouterr().out


def test_cli_refuses_while_serve_lock_is_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    vault, paths = _setup(tmp_path)
    vault.lock()
    monkeypatch.setattr(cli, "_server_running", lambda port: False)
    monkeypatch.setattr(cli, "_get_passphrase", lambda **_: pytest.fail("must not unlock"))
    lock = cli._serve_lock_path(paths)
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(str(__import__("os").getpid()), encoding="utf-8")  # a live process
    assert cli.main(["reimport", "--yes", "--home", str(paths.root)]) == 2
    assert "Close it first" in capsys.readouterr().err
    lock.write_text("999999999", encoding="utf-8")  # crashed long ago
    assert cli._serve_lock_held(paths) is False


def test_saved_merchant_rule_categorizes_on_import_and_reimport(tmp_path: Path) -> None:
    vault, paths = _setup(tmp_path)
    try:
        grocer = _tx(vault, "GROCER")
        assert grocer["needs_review"] in (True, 1)  # no rule yet
        apply_correction_and_learn(vault, grocer["tx_id"], "groceries", create_rule=True)
        # Forget the owner's own review so only the rule can categorize the rebuilt row.
        with vault.write() as conn:
            conn.execute(
                "UPDATE transactions SET categorization_source = 'uncategorized', "
                "category_id = 'uncategorized', needs_review = 1 WHERE tx_id = ?",
                (grocer["tx_id"],),
            )

        run_reimport(paths, vault, None)

        after = _tx(vault, "GROCER")
        assert after["tx_id"] != grocer["tx_id"]
        assert after["category_id"] == "groceries"
        assert after["categorization_source"] == "rule"
        assert after["needs_review"] in (False, 0)
    finally:
        vault.lock()
