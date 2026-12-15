"""SaveTrack export: month-end balances from real imports into a dated private copy."""

from __future__ import annotations

import io
import stat
import xml.etree.ElementTree as ET
import zipfile
from datetime import date
from pathlib import Path

import pytest
from paydar.api.cli import main
from paydar.crypto.envelope import KdfParams
from paydar.ingest.absorb import scan_and_import_inbox
from paydar.ops.savetrack import build_savetrack, row_for
from paydar.store.repos import AccountRow, Repos
from paydar.store.vault import Vault
from paydar_contracts.folder import PaydarPaths

_REPO = Path(__file__).resolve().parents[4]
_SYN = _REPO / "fixtures" / "synthetic"
_PROFILES = _REPO / "services" / "parser" / "profiles"
_PASS = "test-passphrase-123"  # noqa: S105
_M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_MONTHS = ["Jan-26", "Feb-26", "Mar-26", "Apr-26", "May-26", "Jun-26", "Jul-26", "Aug-26",
           "Sep-26", "Oct-26", "Nov-26", "Dec-26"]  # fmt: skip
_COLS = "CDEFGHIJKLMN"
_ROWS = ["INCOME ACCOUNTS", "Checking", "Savings", "Brokerage", "401k",
         "EXPENSE ACCOUNTS", "Credit card", "Car loan"]  # fmt: skip


def _template(path: Path) -> Path:
    def cell(ref: str, text: str = "") -> str:
        return f'<c r="{ref}" t="str"><v>{text}</v></c>'

    rows = ['<row r="1">' + cell("A1", "SaveTrack template") + "</row>"]
    for r, label in enumerate(_ROWS, start=3):
        heads = _MONTHS if r == 3 else [""] * 12
        cells = cell(f"A{r}", label) + "".join(
            cell(f"{c}{r}", h) for c, h in zip(_COLS, heads, strict=True)
        )
        rows.append(f'<row r="{r}">{cells}</row>')
    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<dimension ref="A1:N10"/><sheetData>' + "".join(rows) + "</sheetData></worksheet>"
    )
    with zipfile.ZipFile(path, "w") as book:
        book.writestr("xl/workbook.xml", "<workbook/>")
        book.writestr("xl/worksheets/sheet1.xml", sheet)
    return path


def _values(path: Path) -> dict[str, str]:
    raw = zipfile.ZipFile(io.BytesIO(path.read_bytes())).read("xl/worksheets/sheet1.xml")
    sheet = ET.fromstring(raw)  # noqa: S314
    out = {}
    for c in sheet.iter(f"{_M}c"):
        v = c.find(f"{_M}v")
        if c.get("t") is None and v is not None:
            out[c.get("r", "")] = v.text or ""
    return out


def _vault_with_statements(tmp_path: Path) -> tuple[Vault, PaydarPaths]:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    vault, _ = Vault.init_new(paths, _PASS, kdf=KdfParams(m_kib=8192, t=1, p=1))
    vault.unlock(_PASS)
    for folder, name in (
        ("synthbank", "synthbank/checking/2026-07.ofx"),
        ("synthbank", "synthbank/checking/2026-08.ofx"),
        ("synthcard", "synthcard/credit_card/2026-07.ofx"),
    ):
        target = paths.inbox / folder
        target.mkdir(exist_ok=True)
        (target / f"{folder}-{Path(name).name}").write_bytes((_SYN / name).read_bytes())
        scan_and_import_inbox(
            vault, paths, auto_create_account=True, profiles_dir=_PROFILES, mode="retain"
        )
    return vault, paths


def _expected(vault: Vault, account_type: str, day: date) -> str:
    """Closing balance of the covering statement minus the rows after the day, in dollars."""
    with vault.read() as conn:
        repos = Repos(conn)
        acct = next(a for a in repos.list_accounts() if a.account_type == account_type)
        stmt = next(
            s
            for s in repos.list_statements(account_id=acct.account_id)
            if s.period_start <= day.isoformat() <= s.period_end
        )
        later = sum(
            t.amount_cents
            for t in repos.list_transactions()
            if t.account_id == acct.account_id
            and day.isoformat() < t.post_date <= stmt.period_end
            and t.status == "posted"
        )
    assert stmt.closing_balance_cents is not None
    cents = stmt.closing_balance_cents - later
    sign = "-" if cents < 0 else ""
    return f"{sign}{abs(cents) // 100}.{abs(cents) % 100:02d}"


def test_fills_month_end_balances_into_a_dated_private_copy(tmp_path: Path) -> None:
    vault, _ = _vault_with_statements(tmp_path)
    template = _template(tmp_path / "savetrack-template.xlsx")
    before = template.read_bytes()
    try:
        result = build_savetrack(vault, template, today=date(2026, 12, 14))
        july, aug = date(2026, 7, 28), date(2026, 8, 28)
        values = _values(result.path)
        assert values["I4"] == _expected(vault, "checking", july)
        assert values["J4"] == _expected(vault, "checking", aug)
        assert values["I9"] == _expected(vault, "credit_card", july)
        assert "J9" not in values  # no card statement covers Aug 28: left empty
        assert not any(k.startswith(("C", "D", "E", "F", "G", "H")) for k in values)
        again = build_savetrack(vault, template, today=date(2026, 12, 14))
    finally:
        vault.lock()
    assert result.path.name == "savetrack-2026-12-14.xlsx"
    assert again.path.name == "savetrack-2026-12-14-2.xlsx"
    assert stat.S_IMODE(result.path.stat().st_mode) == 0o600
    assert template.read_bytes() == before
    assert result.accounts_by_row == {"Checking": 1, "Credit card": 1}
    assert result.months_filled == 2


@pytest.mark.parametrize(
    ("account_type", "label", "institution", "row"),
    [
        ("checking", "Everyday", "chase", "Checking"),
        ("cash", "Cash", "manual", "Savings"),
        ("loan", "Hyundai", "hyundai_capital", "Car loan"),
        ("loan", "Loan", "gm_financial", "Car loan"),
        ("loan", "Sofi Loan", "sofi", "Loan"),
        ("mortgage", "Home", "rocket", "Loan"),
        ("credit_card", "Gold", "amex", "Credit card"),
        ("brokerage", "Individual", "fidelity", "Brokerage"),
        ("retirement", "NetBenefits 401(k)", "fidelity", "401k"),
        ("retirement", "Workplace savings", "fidelity", "401k"),
        ("retirement", "Roth IRA", "robinhood", "IRA"),
    ],
)
def test_row_for(account_type: str, label: str, institution: str, row: str) -> None:
    account = AccountRow(
        account_id="a",
        display_label=label,
        institution_key=institution,
        account_class="asset",
        account_type=account_type,
        last4=None,
        owner_label=None,
        include_in_sts=True,
        is_active=True,
        created_at="2026-01-01T00:00:00Z",
    )
    assert row_for(account) == row


def test_cli_prints_counts_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    vault, paths = _vault_with_statements(tmp_path)
    vault.lock()
    template = _template(tmp_path / "savetrack-template.xlsx")
    monkeypatch.setenv("PAYDAR_PASSPHRASE", _PASS)
    code = main(["savetrack", "--template", str(template), "--home", str(paths.root)])
    out = capsys.readouterr().out
    assert code == 0
    assert "Checking: 1 account(s)" in out
    assert "Saved (keep private):" in out
    assert "$" not in out


def test_brokerage_row_from_an_investment_download(tmp_path: Path) -> None:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    vault, _ = Vault.init_new(paths, _PASS, kdf=KdfParams(m_kib=8192, t=1, p=1))
    vault.unlock(_PASS)
    try:
        qfx = _REPO / "services/parser/tests/data/synthbroker-2026-07.qfx"
        (paths.inbox / "synthbroker-2026-07.qfx").write_bytes(qfx.read_bytes())
        scan_and_import_inbox(
            vault, paths, auto_create_account=True, profiles_dir=_PROFILES, mode="retain"
        )
        result = build_savetrack(vault, _template(tmp_path / "t.xlsx"), today=date(2026, 12, 14))
    finally:
        vault.lock()
    # The Jul 31 statement's value: cash events alone cannot rebuild the 28th's market value.
    assert _values(result.path)["I6"] == "6128.49"
    assert result.accounts_by_row == {"Brokerage": 1}
