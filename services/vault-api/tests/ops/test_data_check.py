"""Data Check finds what would make the dashboard wrong or incomplete."""

from __future__ import annotations

import io
import shutil
from pathlib import Path

import pytest
from paydar.crypto.envelope import KdfParams
from paydar.ingest import importer as importer_mod
from paydar.ingest.absorb import scan_and_import_inbox
from paydar.ops.data_check import run_data_check
from paydar.store.vault import Vault
from paydar_contracts.folder import PaydarPaths
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

_REPO = Path(__file__).resolve().parents[4]
_FIX = _REPO / "fixtures" / "synthetic"
_PROFILES = _REPO / "services" / "parser" / "profiles"
_PASS = "test-passphrase-123"  # noqa: S105


def _pdf(lines: list[str]) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    y = 760
    for line in lines:
        c.drawString(40, y, line)
        y -= 14
    c.showPage()
    c.save()
    return buf.getvalue()


def _checking(period: str, opening: str, closing: str, rows: list[str]) -> bytes:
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


@pytest.fixture
def home(tmp_path: Path):  # type: ignore[no-untyped-def]
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    (paths.inbox / "bank").mkdir()
    vault, _ = Vault.init_new(paths, _PASS, kdf=KdfParams(m_kib=8192, t=1, p=1))
    vault.unlock(_PASS)
    yield vault, paths
    vault.lock()


def _scan(vault: Vault, paths: PaydarPaths) -> None:
    scan_and_import_inbox(vault, paths, auto_create_account=True, profiles_dir=_PROFILES)


def _drop(paths: PaydarPaths, name: str, data: bytes) -> None:
    (paths.inbox / "bank" / name).write_bytes(data)


def test_clean_months_are_green(home) -> None:  # type: ignore[no-untyped-def]
    vault, paths = home
    _drop(
        paths,
        "jul.pdf",
        _checking("07/01/2026 - 07/31/2026", "$100.00", "$90.00", ["07/03/2026 CAFE -$10.00"]),
    )
    _drop(
        paths,
        "aug.pdf",
        _checking("08/01/2026 - 08/31/2026", "$90.00", "$70.00", ["08/03/2026 CAFE -$20.00"]),
    )
    _scan(vault, paths)
    report = run_data_check(vault)
    assert report.status == "green", report.counts()
    assert report.counts()["statements_reconciled"] == 2
    assert report.total_assets_cents == 7000
    assert len(report.spot_check) == 2


def test_balance_not_carried_and_missing_month_are_found(home) -> None:  # type: ignore[no-untyped-def]
    vault, paths = home
    _drop(
        paths,
        "jul.pdf",
        _checking("07/01/2026 - 07/31/2026", "$100.00", "$90.00", ["07/03/2026 CAFE -$10.00"]),
    )
    _drop(
        paths,
        "aug.pdf",
        _checking("08/01/2026 - 08/31/2026", "$95.00", "$75.00", ["08/03/2026 CAFE -$20.00"]),
    )
    _drop(
        paths,
        "oct.pdf",
        _checking("10/01/2026 - 10/31/2026", "$75.00", "$65.00", ["10/03/2026 CAFE -$10.00"]),
    )
    _scan(vault, paths)
    report = run_data_check(vault)
    n = report.counts()
    assert report.status == "red"
    assert n["balance_chain_breaks"] == 1  # July closed at 90, August opened at 95
    assert n["missing_periods"] == 1  # September
    (acct,) = report.accounts
    assert acct.chain_breaks[0].delta_cents == 500


def test_twin_accounts_and_double_rows_from_before_the_fix_are_red(
    home, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    vault, paths = home
    monkeypatch.setattr(importer_mod, "account_by_content", lambda *a, **k: None)
    monkeypatch.setattr(importer_mod, "copied_rows", lambda *a, **k: {})
    bank = _FIX / "synthbank" / "checking"
    for name in ("2026-07.csv", "2026-07.ofx"):  # two accounts, as the old code made them
        shutil.copy(bank / name, paths.inbox / "bank" / f"synthbank-{name}")
        _scan(vault, paths)
    report = run_data_check(vault)
    assert report.status == "red"
    assert report.counts()["twin_accounts"] == 1


def test_rows_stored_twice_in_one_account_are_counted(
    home, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    vault, paths = home
    monkeypatch.setattr(importer_mod, "copied_rows", lambda *a, **k: {})
    rows = ["07/03/2026 CAFE -$10.00", "07/09/2026 GROCER -$40.00"]
    _drop(paths, "a.pdf", _checking("07/01/2026 - 07/31/2026", "$100.00", "$50.00", rows))
    _drop(
        paths,
        "b.pdf",
        _checking(
            "07/01/2026 - 07/31/2026",
            "$100.00",
            "$50.00",
            ["07/04/2026 CAFE #12 AUSTIN TX -$10.00", "07/09/2026 THE GROCER 88 -$40.00"],
        ),
    )
    _scan(vault, paths)
    assert run_data_check(vault).counts()["rows_stored_twice"] == 2


def test_stale_account_and_mismatch_are_flagged(home) -> None:  # type: ignore[no-untyped-def]
    vault, paths = home
    _drop(
        paths,
        "jan.pdf",
        _checking("01/01/2026 - 01/31/2026", "$100.00", "$80.00", ["01/03/2026 CAFE -$10.00"]),
    )
    card = _pdf(
        [
            "SynthCard Credit Card Statement",
            "Card ending in 7777",
            "Statement Period: 07/01/2026 - 07/31/2026",
            "Previous Balance: $0.00",
            "New Balance: $10.00",
            "07/05/2026 STREAMING CO $10.00",
        ]
    )
    _drop(paths, "card.pdf", card)
    _scan(vault, paths)
    n = run_data_check(vault).counts()
    assert n["statements_mismatched"] == 1  # January: 100 - 10 is not 80
    assert n["accounts_stale"] == 1  # checking stops in January, the card runs to July


def test_check_changes_nothing(home) -> None:  # type: ignore[no-untyped-def]
    vault, paths = home
    _drop(
        paths,
        "jul.pdf",
        _checking("07/01/2026 - 07/31/2026", "$100.00", "$90.00", ["07/03/2026 CAFE -$10.00"]),
    )
    _scan(vault, paths)
    before = (
        vault.enc_db_bytes() if hasattr(vault, "enc_db_bytes") else paths.enc_db_path.read_bytes()
    )
    run_data_check(vault)
    after = (
        vault.enc_db_bytes() if hasattr(vault, "enc_db_bytes") else paths.enc_db_path.read_bytes()
    )
    assert before == after


def test_cli_prints_counts_only_and_keeps_details_private(
    home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:  # type: ignore[no-untyped-def]
    from paydar.api import cli  # noqa: PLC0415

    vault, paths = home
    _drop(
        paths,
        "jul.pdf",
        _checking("07/01/2026 - 07/31/2026", "$100.00", "$90.00", ["07/03/2026 CAFE -$10.00"]),
    )
    _scan(vault, paths)
    vault.lock()
    monkeypatch.setattr(cli, "_get_passphrase", lambda **_: _PASS)
    code = cli.main(["--home", str(paths.root), "data-check"])
    out = capsys.readouterr().out
    assert code == 0
    assert "Data Check: GREEN" in out
    assert "CAFE" not in out and "90.00" not in out and "Synthbank" not in out
    report = Path(out.strip().rsplit(": ", 1)[1])
    assert report.stat().st_mode & 0o777 == 0o600
    assert "CAFE" in report.read_text()
    vault.unlock(_PASS)  # fixture teardown locks it


@pytest.mark.parametrize(
    ("key", "want"),
    [
        ("rows_stored_twice", "red"),
        ("twin_accounts", "red"),
        ("statements_mismatched", "red"),
        ("balance_chain_breaks", "red"),
        ("missing_periods", "amber"),
        ("accounts_stale", "amber"),
        ("accounts_without_balance", "amber"),
        ("accounts_with_old_balance", "amber"),
        ("liabilities_with_credit_balance", "amber"),
        ("statements_unchecked", "green"),  # most CSVs carry no balances: not a fault
    ],
)
def test_each_finding_sets_its_verdict(key: str, want: str) -> None:
    from paydar.ops.data_check import _LABELS, _status  # noqa: PLC0415

    counts = dict.fromkeys(_LABELS, 0)
    counts[key] = 1
    assert _status(counts) == want


def test_chain_is_checked_across_an_overlapping_copy(home) -> None:  # type: ignore[no-untyped-def]
    vault, paths = home
    _drop(
        paths,
        "jan.pdf",
        _checking("01/01/2026 - 01/31/2026", "$100.00", "$90.00", ["01/03/2026 CAFE -$10.00"]),
    )
    _drop(paths, "mid.pdf", _checking("01/05/2026 - 02/03/2026", "$90.00", "$90.00", []))
    _drop(
        paths,
        "feb.pdf",
        _checking("02/01/2026 - 02/28/2026", "$95.00", "$85.00", ["02/03/2026 CAFE -$10.00"]),
    )
    _scan(vault, paths)
    (acct,) = run_data_check(vault).accounts
    assert any(b.delta_cents == 500 for b in acct.chain_breaks)  # January 90 -> February 95


def test_scan_survives_a_failing_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import base64  # noqa: PLC0415

    from fastapi.testclient import TestClient  # noqa: PLC0415
    from paydar.api import http as http_mod  # noqa: PLC0415

    def boom(_vault: Vault) -> None:
        raise RuntimeError("check broke")

    monkeypatch.setattr(http_mod, "run_data_check", boom)
    paths = PaydarPaths(tmp_path / "h")
    paths.ensure_layout()
    client = TestClient(http_mod.create_app(paths, kdf=KdfParams.TEST), base_url="http://127.0.0.1")
    assert client.post("/api/v1/init", json={"passphrase": _PASS}).status_code == 200
    assert client.post("/api/v1/unlock", json={"passphrase": _PASS}).status_code == 200
    pdf = _checking("07/01/2026 - 07/31/2026", "$100.00", "$90.00", ["07/03/2026 CAFE -$10.00"])
    up = {"filename": "jul.pdf", "content_b64": base64.b64encode(pdf).decode("ascii")}
    assert client.post("/api/v1/inbox/upload", json=up).status_code == 200
    scan = client.post("/api/v1/inbox/scan", json={"mode": "retain", "auto_create_accounts": True})
    assert scan.status_code == 200
    assert scan.json()["files_processed"] == 1 and scan.json()["data_check"] is None
