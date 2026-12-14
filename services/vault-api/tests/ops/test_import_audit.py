"""Import audit: re-read every file, compare with the vault, keep amounts out of the summary."""

from __future__ import annotations

import io
from pathlib import Path

from paydar.crypto.envelope import KdfParams
from paydar.ingest.absorb import scan_and_import_inbox
from paydar.ops.import_audit import render_report, run_import_audit, summary_lines
from paydar.store.repos import Repos
from paydar.store.vault import Vault
from paydar_contracts.folder import PaydarPaths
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


def _good(month: int) -> list[str]:
    return [
        "SynthBank Checking Statement",
        "Account Number: XXXX-4821",
        f"Statement Period: {month:02d}/01/2026 - {month:02d}/28/2026",
        "Opening Balance: $1,000.00",
        "Closing Balance: $1,250.00",
        f"{month:02d}/05/2026 ACME PAYROLL $300.00",
        f"{month:02d}/09/2026 GROCER -$50.00",
    ]


_BAD = [
    "SynthBank Checking Statement",
    "Account Number: XXXX-4821",
    "Statement Period: 09/01/2026 - 09/30/2026",
    "Opening Balance: $1,250.00",
    "Closing Balance: $9,999.00",
    "09/05/2026 ACME PAYROLL $300.00",
]


def _home(tmp_path: Path) -> PaydarPaths:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    folder = paths.inbox / "Main Bank"
    folder.mkdir()
    (folder / "jul.pdf").write_bytes(_pdf(_good(7)))
    (folder / "sep.pdf").write_bytes(_pdf(_BAD))
    return paths


def test_files_only_audit_flags_mismatch_and_gap(tmp_path: Path) -> None:
    result = run_import_audit(_home(tmp_path))
    assert not result.vault_checked
    assert len(result.files) == 2
    assert result.coverage["Main Bank"] == ["2026-07", "2026-09"]
    assert result.gaps["Main Bank"] == ["2026-08"]
    issues = [i for f in result.files for i in f.issues]
    assert any("don't add up" in i for i in issues)
    assert sum(f.ok for f in result.files) == 1


def test_vault_comparison_matches_imported_rows(tmp_path: Path) -> None:
    paths = _home(tmp_path)
    vault, _ = Vault.init_new(paths, "test-passphrase-123", kdf=KdfParams(m_kib=8192, t=1, p=1))
    vault.unlock("test-passphrase-123")
    try:
        scan_and_import_inbox(vault, paths, auto_create_account=True)
        with vault.read() as conn:
            result = run_import_audit(paths, repos=Repos(conn))
    finally:
        vault.lock()
    assert result.vault_checked
    good = next(f for f in result.files if f.statements[0].period_end.month == 7)
    assert good.ok, good.issues
    assert good.statements[0].stored_rows == good.statements[0].rows == 2
    assert good.statements[0].stored_recon == "reconciled"
    bad = next(f for f in result.files if f.statements[0].period_end.month == 9)
    assert any("vault reconciliation mismatch" in i for i in bad.issues)


def test_summary_has_no_amounts_or_file_names(tmp_path: Path) -> None:
    result = run_import_audit(_home(tmp_path))
    text = "\n".join(summary_lines(result))
    assert "$" not in text
    assert "jul.pdf" not in text and "4821" not in text
    report = render_report(result, "now")
    assert "$1,250.00" in report  # full report keeps amounts (local Exports/ only)
