"""An investment download imports end to end: account, holdings, math check, net worth."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

from paydar.advisor.planner import compute_net_worth
from paydar.crypto.envelope import KdfParams
from paydar.ingest.absorb import scan_and_import_inbox
from paydar.ingest.importer import import_parsed
from paydar.insights.safe_to_spend import compute_dashboard_insights
from paydar.store.repos import Repos
from paydar.store.vault import Vault
from paydar_contracts.folder import PaydarPaths
from paydar_contracts.parse import AccountHint, FileMeta, ParsedRow, ParsedStatement, ParseResult

_REPO = Path(__file__).resolve().parents[4]
_QFX = _REPO / "services/parser/tests/data/synthbroker-2026-07.qfx"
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
        assert (stmt.recon_status, stmt.closing_balance_cents) == ("pending", 612_849)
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


def test_a_broker_statement_without_holdings_is_not_failed_by_market_moves(
    tmp_path: Path,
) -> None:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    vault, _ = Vault.init_new(paths, "broker-pdf-passphrase", kdf=KdfParams(m_kib=8192, t=1, p=1))
    vault.unlock("broker-pdf-passphrase")
    # Opening 1,000.00 + a 10.00 dividend, closing 1,250.00: the market moved, nothing is wrong.
    stmt = ParsedStatement(
        account_hint=AccountHint(
            institution_key="fidelity", account_type="brokerage", last4="1234"
        ),
        period_start=date(2026, 7, 1),
        period_end=date(2026, 7, 31),
        opening_balance_cents=100_000,
        closing_balance_cents=125_000,
        balance_source="statement",
        rows=[ParsedRow(post_date=date(2026, 7, 15), amount_cents=1_000, raw_description="DIV")],
    )
    now = datetime.now(tz=UTC)
    meta = FileMeta(
        file_sha256="9" * 64,
        source_name_hint="b.pdf",
        size_bytes=1,
        file_mtime=now,
        detected_at=now,
    )
    parsed = ParseResult(
        job_id="j", file_sha256="9" * 64, parser_id="pdf_v1", file_format="pdf", statements=[stmt]
    )
    try:
        assert import_parsed(vault, parsed, meta, auto_create_account=True).status == "imported"
        with vault.read() as conn:
            (row,) = Repos(conn).list_statements()
    finally:
        vault.lock()
    assert (row.recon_status, row.closing_balance_cents) == ("pending", 125_000)
