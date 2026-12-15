"""Trends: net worth at each month end, and money in and out per month."""

from __future__ import annotations

from pathlib import Path

from paydar.crypto.envelope import KdfParams
from paydar.ingest.absorb import scan_and_import_inbox
from paydar.insights.trends import cash_flow_history, net_worth_history
from paydar.store.vault import Vault
from paydar_contracts.folder import PaydarPaths

_REPO = Path(__file__).resolve().parents[4]
_SYN = _REPO / "fixtures/synthetic"
_PROFILES = _REPO / "services/parser/profiles"
_PASS = "trends-passphrase"  # noqa: S105


def _vault(tmp_path: Path) -> Vault:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    vault, _ = Vault.init_new(paths, _PASS, kdf=KdfParams(m_kib=8192, t=1, p=1))
    vault.unlock(_PASS)
    for folder, name in (
        ("synthbank", "synthbank/checking/2026-07.ofx"),
        ("synthbank", "synthbank/checking/2026-08.ofx"),
        ("synthcard", "synthcard/credit_card/2026-07.ofx"),
    ):
        (paths.inbox / folder).mkdir(exist_ok=True)
        (paths.inbox / folder / f"{folder}-{Path(name).name}").write_bytes(
            (_SYN / name).read_bytes()
        )
        scan_and_import_inbox(
            vault, paths, auto_create_account=True, profiles_dir=_PROFILES, mode="retain"
        )
    return vault


def test_net_worth_at_each_month_end_says_what_it_covers(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    try:
        points = net_worth_history(vault)
    finally:
        vault.lock()
    assert [p.month for p in points] == ["2026-07", "2026-08"]
    july, aug = points
    assert (july.accounts_covered, july.accounts_open) == (2, 2)
    assert july.net_worth_cents == july.assets_cents - july.liabilities_cents
    assert july.liabilities_cents > 0
    assert (aug.accounts_covered, aug.accounts_open) == (1, 2)  # no August card statement


def test_cash_flow_per_month(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    try:
        points = cash_flow_history(vault, months=2)
    finally:
        vault.lock()
    assert [p.month for p in points] == ["2026-07", "2026-08"]
    assert all(p.net_cents == p.income_cents - p.spending_cents for p in points)
    assert points[0].income_cents > 0


def test_empty_vault_has_no_trends(tmp_path: Path) -> None:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    vault, _ = Vault.init_new(paths, _PASS, kdf=KdfParams(m_kib=8192, t=1, p=1))
    vault.unlock(_PASS)
    try:
        assert net_worth_history(vault) == []
        assert cash_flow_history(vault) == []
    finally:
        vault.lock()


def test_an_investment_download_counts_only_in_the_month_it_is_dated(tmp_path: Path) -> None:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    vault, _ = Vault.init_new(paths, _PASS, kdf=KdfParams(m_kib=8192, t=1, p=1))
    vault.unlock(_PASS)
    qfx = (_REPO / "services/parser/tests/data/synthbroker-2026-07.qfx").read_bytes()
    # A 90-day download: activity from May, positions valued on Jul 31.
    (paths.inbox / "synthbroker-90d.qfx").write_bytes(
        qfx.replace(b"<DTSTART>20260701", b"<DTSTART>20260503")
    )
    try:
        scan_and_import_inbox(
            vault, paths, auto_create_account=True, profiles_dir=_PROFILES, mode="retain"
        )
        points = net_worth_history(vault)
    finally:
        vault.lock()
    assert [(p.month, p.accounts_covered, p.assets_cents) for p in points] == [
        ("2026-05", 0, 0),
        ("2026-06", 0, 0),
        ("2026-07", 1, 612_849),
    ]
