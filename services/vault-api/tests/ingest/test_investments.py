"""An investment download imports end to end: account, holdings, math check, net worth."""

from __future__ import annotations

from pathlib import Path

from paydar.advisor.planner import compute_net_worth
from paydar.crypto.envelope import KdfParams
from paydar.ingest.absorb import scan_and_import_inbox
from paydar.insights.safe_to_spend import compute_dashboard_insights
from paydar.store.repos import Repos
from paydar.store.vault import Vault
from paydar_contracts.folder import PaydarPaths

_REPO = Path(__file__).resolve().parents[4]
_QFX = _REPO / "fixtures/synthetic/synthbroker/brokerage/2026-07.qfx"
_PROFILES = _REPO / "services/parser/profiles"
_PASS = "investments-passphrase"  # noqa: S105


def _imported(tmp_path: Path) -> Vault:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    vault, _ = Vault.init_new(paths, _PASS, kdf=KdfParams(m_kib=8192, t=1, p=1))
    vault.unlock(_PASS)
    (paths.inbox / "synthbroker-2026-07.qfx").write_bytes(_QFX.read_bytes())
    outs = scan_and_import_inbox(
        vault, paths, auto_create_account=True, profiles_dir=_PROFILES, mode="retain"
    )
    assert [o.status for o in outs] == ["imported"]
    return vault


def test_holdings_math_and_cash_events_are_stored(tmp_path: Path) -> None:
    vault = _imported(tmp_path)
    try:
        with vault.read() as conn:
            repos = Repos(conn)
            (acct,) = repos.list_accounts()
            (stmt,) = repos.list_statements()
            held = repos.list_holdings(statement_id=stmt.statement_id)
            txs = repos.list_transactions()
        assert (acct.account_type, acct.account_class, acct.last4) == ("brokerage", "asset", "4321")
        assert (stmt.recon_status, stmt.closing_balance_cents) == ("reconciled", 612_849)
        assert sum(h.market_value_cents for h in held) == 612_849
        assert {h.symbol for h in held} == {"EXMP", "EXTMX", None}
        assert sorted(t.amount_cents for t in txs) == [-250, 1_234, 100_000]
    finally:
        vault.lock()


def test_value_counts_in_net_worth_not_in_safe_to_spend(tmp_path: Path) -> None:
    vault = _imported(tmp_path)
    try:
        assert compute_net_worth(vault).total_assets_cents == 612_849
        assert compute_dashboard_insights(vault).liquid_balance_cents == 0
    finally:
        vault.lock()
