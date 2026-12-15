"""Holdings are stored per statement and go away with it."""

from __future__ import annotations

from pathlib import Path

from paydar.crypto.envelope import KdfParams
from paydar.store.repos import NewAccount, NewIngestionLog, NewStatement, Repos
from paydar.store.vault import Vault
from paydar_contracts.folder import PaydarPaths
from paydar_contracts.parse import ParsedHolding

_PASS = "holdings-repo-passphrase"  # noqa: S105


def test_holdings_round_trip_and_cascade(tmp_path: Path) -> None:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    vault, _ = Vault.init_new(paths, _PASS, kdf=KdfParams(m_kib=8192, t=1, p=1))
    vault.unlock(_PASS)
    try:
        with vault.write() as conn:
            repos = Repos(conn)
            repos.upsert_ingestion_log(
                NewIngestionLog(file_sha256="f" * 64, source_name_hint="x.ofx")
            )
            acct = repos.create_account(
                NewAccount(
                    display_label="Brokerage",
                    institution_key="fidelity",
                    account_class="asset",
                    account_type="brokerage",
                    last4="1234",
                )
            )
            stmt = repos.create_statement(
                NewStatement(
                    account_id=acct.account_id,
                    file_sha256="f" * 64,
                    period_start="2026-07-01",
                    period_end="2026-07-31",
                    opening_balance_cents=None,
                    closing_balance_cents=1_100_050,
                    balance_source="statement",
                    recon_status="reconciled",
                )
            )
            repos.add_holdings(
                stmt.statement_id,
                acct.account_id,
                stmt.period_end,
                [
                    ParsedHolding(
                        symbol="AAA",
                        description="Example Index Fund",
                        security_type="fund",
                        quantity="12.3456",
                        unit_price="81.0123",
                        market_value_cents=1_000_050,
                        cost_basis_cents=900_000,
                    ),
                    ParsedHolding(
                        description="Cash",
                        security_type="cash",
                        quantity="1000",
                        market_value_cents=100_000,
                    ),
                ],
            )
        with vault.read() as conn:
            held = Repos(conn).list_holdings(statement_id=stmt.statement_id)
        assert [(h.symbol, h.quantity, h.market_value_cents) for h in held] == [
            ("AAA", "12.3456", 1_000_050),
            (None, "1000", 100_000),
        ]
        assert sum(h.market_value_cents for h in held) == 1_100_050

        with vault.write() as conn:
            conn.execute("DELETE FROM statements WHERE statement_id = ?", (stmt.statement_id,))
        with vault.read() as conn:
            assert Repos(conn).list_holdings() == []
    finally:
        vault.lock()
