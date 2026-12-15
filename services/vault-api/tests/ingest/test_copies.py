"""The same month from several files (PDF, CSV, OFX/QFX) is stored once, in one account."""

from __future__ import annotations

import csv
import io
from datetime import date
from pathlib import Path

import pytest
from paydar.categorize.rules import apply_correction_and_learn
from paydar.crypto.envelope import KdfParams
from paydar.ingest import importer as importer_mod
from paydar.ingest.absorb import scan_and_import_inbox
from paydar.ingest.importer import CopyLink
from paydar.ledger.copies import Row, pair_copies
from paydar.ops.data_check import run_data_check
from paydar.ops.reimport import _same_merchant_first, run_reimport
from paydar.store.repos import Repos
from paydar.store.vault import Vault
from paydar_contracts.folder import PaydarPaths
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

_REPO = Path(__file__).resolve().parents[4]
_FIX = _REPO / "fixtures" / "synthetic" / "synthbank" / "checking"
_PROFILES = _REPO / "services" / "parser" / "profiles"
_PASS = "test-passphrase-123"  # noqa: S105


def _pdf(lines: list[str]) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    y = 760
    c.setFont("Helvetica", 9)
    for line in lines:
        c.drawString(40, y, line)
        y -= 13
    c.showPage()
    c.save()
    return buf.getvalue()


def _july_pdf(closing_shift: float = 0.0) -> bytes:
    """The July CSV, printed the way a bank PDF shows it."""
    rows = list(csv.DictReader((_FIX / "2026-07.csv").read_text().splitlines()))
    first = rows[0]
    opening = float(first["Balance"]) - float(first["Amount"])
    lines = [
        "SynthBank Checking Statement",
        "Account Number: XXXX-6789",
        "Statement Period: 07/01/2026 - 07/31/2026",
        f"Opening Balance: ${opening:,.2f}",
        f"Closing Balance: ${float(rows[-1]['Balance']) + closing_shift:,.2f}",
    ]
    for r in rows:
        amt = float(r["Amount"])
        sign = "-" if amt < 0 else ""
        lines.append(f"{r['Date']} {r['Description']} {sign}${abs(amt):,.2f}")
    return _pdf(lines)


def _home(tmp_path: Path) -> tuple[Vault, PaydarPaths]:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    vault, _ = Vault.init_new(paths, _PASS, kdf=KdfParams(m_kib=8192, t=1, p=1))
    vault.unlock(_PASS)
    return vault, paths


def _drop(paths: PaydarPaths, name: str, data: bytes) -> None:
    folder = paths.inbox / "synthbank"
    folder.mkdir(exist_ok=True)
    (folder / name).write_bytes(data)


def _scan(vault: Vault, paths: PaydarPaths) -> None:
    outs = scan_and_import_inbox(
        vault, paths, auto_create_account=True, profiles_dir=_PROFILES, mode="retain"
    )
    assert all(o.status == "imported" for o in outs), [o.status for o in outs]


def _counts(vault: Vault) -> tuple[int, int]:
    with vault.read() as conn:
        repos = Repos(conn)
        return len(repos.list_accounts(active_only=True)), len(repos.list_transactions())


_FILES = {
    "csv": (_FIX / "2026-07.csv").read_bytes,
    "ofx": (_FIX / "2026-07.ofx").read_bytes,
    "pdf": _july_pdf,
}


@pytest.mark.parametrize(
    "order", [("csv", "ofx"), ("ofx", "csv"), ("pdf", "csv", "ofx"), ("csv", "pdf", "ofx")]
)
def test_same_month_in_every_format_is_stored_once(tmp_path: Path, order: tuple[str, ...]) -> None:
    vault, paths = _home(tmp_path)
    try:
        for n, kind in enumerate(order):
            _drop(paths, f"synthbank-2026-07-{n}.{kind}", _FILES[kind]())
            _scan(vault, paths)  # one at a time: the order of arrival must not matter
        assert _counts(vault) == (1, 16)
    finally:
        vault.lock()


def test_pdf_alone_reads_all_sixteen_rows(tmp_path: Path) -> None:
    vault, paths = _home(tmp_path)
    try:
        _drop(paths, "synthbank-2026-07.pdf", _july_pdf())
        _scan(vault, paths)
        assert _counts(vault) == (1, 16)
    finally:
        vault.lock()


def test_two_identical_coffees_stay_two() -> None:
    d = date(2026, 7, 9)
    new = [Row(-450, d, d), Row(-450, d, d)]
    assert len(pair_copies(new, [Row(-450, d, d), Row(-450, d, d)])) == 2
    assert len(pair_copies(new, [Row(-450, d, d)])) == 1  # one stored copy pairs once


def test_close_dates_pair_far_dates_and_other_amounts_do_not() -> None:
    d = date(2026, 7, 9)
    assert pair_copies([Row(-450, d, date(2026, 7, 11))], [Row(-450, d, d)]) == [(0, 0)]
    assert pair_copies([Row(-450, date(2026, 7, 20), date(2026, 7, 20))], [Row(-450, d, d)]) == []
    assert pair_copies([Row(-451, d, d)], [Row(-450, d, d)]) == []


def test_back_to_back_months_keep_a_repeating_payment(tmp_path: Path) -> None:
    """Statements that share one boundary day must not swallow next month's same-amount bill."""
    vault, paths = _home(tmp_path)

    def month(period: str, opening: str, closing: str, rows: list[str]) -> bytes:
        return _pdf(
            [
                "SynthBank Checking Statement",
                "Account Number: XXXX-6789",
                f"Statement Period: {period}",
                f"Opening Balance: {opening}",
                f"Closing Balance: {closing}",
                *rows,
            ]
        )

    try:
        _drop(
            paths,
            "jul.pdf",
            month("07/01/2026 - 07/31/2026", "$500.00", "$450.00", ["07/30/2026 GYM -$50.00"]),
        )
        _scan(vault, paths)
        _drop(
            paths,
            "aug.pdf",
            month("07/31/2026 - 08/31/2026", "$450.00", "$400.00", ["08/01/2026 GYM -$50.00"]),
        )
        _scan(vault, paths)
        assert _counts(vault) == (1, 2)
    finally:
        vault.lock()


def test_two_cards_with_the_same_charges_stay_apart(tmp_path: Path) -> None:
    vault, paths = _home(tmp_path)

    def card(last4: str) -> bytes:
        return _pdf(
            [
                "SynthCard Credit Card Statement",
                f"Card ending in {last4}",
                "Statement Period: 07/01/2026 - 07/31/2026",
                "Previous Balance: $0.00",
                "New Balance: $60.00",
                "07/05/2026 STREAMING CO $20.00",
                "07/12/2026 STREAMING CO $20.00",
                "07/19/2026 STREAMING CO $20.00",
            ]
        )

    try:
        _drop(paths, "a.pdf", card("1111"))
        _drop(paths, "b.pdf", card("2222"))
        _scan(vault, paths)
        assert _counts(vault) == (2, 6)
    finally:
        vault.lock()


def test_reimport_folds_twin_accounts_and_keeps_reviews(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A vault filled before this fix (CSV and OFX in two accounts) is repaired by reimport."""
    vault, paths = _home(tmp_path)
    try:
        with monkeypatch.context() as old_code:
            old_code.setattr(importer_mod, "account_by_content", lambda *a, **k: None)
            old_code.setattr(importer_mod, "copied_rows", lambda *a, **k: {})
            _drop(paths, "synthbank-2026-07.csv", _FILES["csv"]())
            _scan(vault, paths)
            _drop(paths, "synthbank-2026-07.ofx", _FILES["ofx"]())
            _scan(vault, paths)
        assert _counts(vault) == (2, 32)  # the bug as it was

        with vault.read() as conn:
            target = next(
                t for t in Repos(conn).list_transactions() if "TARGET" in t.raw_description
            )
        apply_correction_and_learn(vault, target.tx_id, "groceries", create_rule=False)

        result = run_reimport(paths, vault, None, profiles_dir=_PROFILES)
        assert result.annotations_unmatched == []
        assert _counts(vault) == (1, 16)
        with vault.read() as conn:
            kept = [
                t
                for t in Repos(conn).list_transactions()
                if (t.post_date, t.amount_cents) == (target.post_date, target.amount_cents)
            ]
        assert [(t.category_id, t.categorization_source) for t in kept] == [("groceries", "user")]
        ok, _ = vault.verify_chain()
        assert ok
    finally:
        vault.lock()


def _to(paths: PaydarPaths, folder: str, name: str, data: bytes) -> None:
    (paths.inbox / folder).mkdir(exist_ok=True)
    (paths.inbox / folder / name).write_bytes(data)


def test_printed_number_wins_over_content_and_is_never_doubled(tmp_path: Path) -> None:
    vault, paths = _home(tmp_path)
    try:
        _drop(paths, "synthbank-2026-07.csv", _FILES["csv"]())  # no number: its own account
        _scan(vault, paths)
        _drop(paths, "synthbank-2026-08.ofx", (_FIX / "2026-08.ofx").read_bytes())
        _scan(vault, paths)  # printed number, no shared month yet: a second account
        _drop(paths, "synthbank-2026-07.pdf", _july_pdf())
        _scan(vault, paths)
        with vault.read() as conn:
            numbered = conn.execute(
                "SELECT COUNT(*) FROM accounts WHERE last4 = '6789' AND is_active = 1"
            ).fetchone()[0]
        assert numbered == 1  # the PDF went to its printed number, not the CSV's account
        assert run_data_check(vault).counts()["twin_accounts"] == 1  # and the check says so

        run_reimport(paths, vault, None, profiles_dir=_PROFILES)
        n = run_data_check(vault).counts()
        assert (n["accounts"], n["twin_accounts"], n["rows_stored_twice"]) == (1, 0, 0)
    finally:
        vault.lock()


def test_reimport_never_overwrites_work_on_a_row_it_keeps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, paths = _home(tmp_path)
    try:
        with monkeypatch.context() as old_code:
            old_code.setattr(importer_mod, "copied_rows", lambda *a, **k: {})
            _to(paths, "ofx", "synthbank-2026-07.ofx", _FILES["ofx"]())
            _scan(vault, paths)
            _to(paths, "csv", "synthbank-2026-07.csv", _FILES["csv"]())
            _scan(vault, paths)
        with vault.write() as conn:
            rows = [t for t in Repos(conn).list_transactions() if "PAYROLL" in t.raw_description]
            first = min(rows, key=lambda t: t.post_date)
            pdf_row, csv_row = sorted(
                (t for t in rows if t.post_date == first.post_date), key=lambda t: t.statement_id
            )
            for t, note in ((pdf_row, "kept note"), (csv_row, "copy note")):
                conn.execute("UPDATE transactions SET note = ? WHERE tx_id = ?", (note, t.tx_id))

        result = run_reimport(paths, vault, {"csv"}, profiles_dir=_PROFILES)

        with vault.read() as conn:
            notes = sorted(
                r[0] for r in conn.execute("SELECT note FROM transactions WHERE note IS NOT NULL")
            )
        assert "kept note" in notes
        assert len(result.annotations_unmatched) == 1  # reported, never written over
    finally:
        vault.lock()


def test_a_failed_math_copy_never_swallows_a_clean_one(tmp_path: Path) -> None:
    vault, paths = _home(tmp_path)
    try:
        _drop(paths, "synthbank-2026-07.pdf", _july_pdf(closing_shift=100.0))
        _scan(vault, paths)
        _drop(paths, "synthbank-2026-07.ofx", _FILES["ofx"]())
        _scan(vault, paths)
        with vault.read() as conn:
            statuses = [s.recon_status for s in Repos(conn).list_statements()]
        assert "mismatch" in statuses
        assert _counts(vault)[1] == 32  # the clean OFX rows are stored, so the month counts
    finally:
        vault.lock()


def test_statements_sharing_only_a_boundary_day_are_not_copies() -> None:
    from paydar.ingest.copies import _window  # noqa: PLC0415

    jan, feb = (date(2026, 1, 1), date(2026, 1, 31)), (date(2026, 1, 31), date(2026, 2, 28))
    assert _window(*jan, *feb) is None
    assert _window(*jan, date(2026, 1, 20), date(2026, 2, 19)) is not None


@pytest.mark.parametrize(
    ("shared", "considered", "total", "same"),
    [
        (8, 10, 10, True),
        (3, 3, 13, False),  # a long file grazing another account's month
        (2, 2, 2, False),  # too few rows to decide
        (5, 10, 10, False),  # most covered rows differ
    ],
)
def test_one_account_threshold(shared: int, considered: int, total: int, same: bool) -> None:
    from paydar.ingest.copies import looks_like_one_account  # noqa: PLC0415

    assert looks_like_one_account(shared, considered, total) is same


def test_a_moved_review_prefers_the_kept_row_with_the_same_merchant() -> None:
    """Two kept rows share a day and amount: the review goes to the one from the same shop."""
    links = [
        CopyLink("sha", "2026-07-03", -500, "starbucks", "tx_coffee"),
        CopyLink("sha", "2026-07-03", -500, "shell", "tx_fuel"),
        CopyLink("sha", "2026-07-03", -500, "starbucks", "tx_coffee_2"),
    ]
    assert [lk.kept_tx_id for lk in _same_merchant_first(links, "shell")] == [
        "tx_fuel",
        "tx_coffee",
        "tx_coffee_2",
    ]
    assert [lk.kept_tx_id for lk in _same_merchant_first(links, "target")] == [
        "tx_coffee",
        "tx_fuel",
        "tx_coffee_2",
    ]
