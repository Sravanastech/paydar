"""Shared fixtures for goals, forecast and alerts tests (Wave 1.5-1.7)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from paydar.crypto.envelope import KdfParams
from paydar.store.repos import (
    NewAccount,
    NewIngestionLog,
    NewStatement,
    NewTransaction,
    Repos,
)
from paydar.store.vault import Vault
from paydar_contracts.clock import FakeClock
from paydar_contracts.folder import PaydarPaths

PASSPHRASE = "planning-passphrase-1234"  # noqa: S105 - test fixture
TODAY = date(2026, 12, 12)


class Seeder:
    """Writes accounts, statements and transactions into an unlocked vault."""

    def __init__(self, vault: Vault, clock: FakeClock) -> None:
        self.vault = vault
        self.clock = clock
        self._n = 0

    def _next(self) -> int:
        self._n += 1
        return self._n

    def account(
        self,
        *,
        label: str = "Checking",
        account_type: str = "checking",
        account_class: str = "asset",
        last4: str = "4242",
        include_in_sts: bool = True,
    ) -> str:
        with self.vault.write() as conn:
            acct = Repos(conn, clock=self.clock).create_account(
                NewAccount(
                    display_label=label,
                    institution_key="chase",
                    account_class=account_class,
                    account_type=account_type,
                    last4=last4,
                    include_in_sts=include_in_sts,
                )
            )
        return acct.account_id

    def statement(
        self,
        account_id: str,
        *,
        period_start: str,
        period_end: str,
        closing_cents: int | None,
    ) -> str:
        sha = f"{self._next():064x}"
        with self.vault.write() as conn:
            repos = Repos(conn, clock=self.clock)
            repos.upsert_ingestion_log(
                NewIngestionLog(
                    file_sha256=sha,
                    source_name_hint="s.ofx",
                    file_format="ofx",
                    parser_id="ofx_v1",
                    status="imported",
                    lifecycle="imported",
                )
            )
            stmt = repos.create_statement(
                NewStatement(
                    account_id=account_id,
                    file_sha256=sha,
                    period_start=period_start,
                    period_end=period_end,
                    opening_balance_cents=0,
                    closing_balance_cents=closing_cents,
                    balance_source="statement",
                )
            )
        return stmt.statement_id

    def tx(  # noqa: PLR0913
        self,
        account_id: str,
        statement_id: str,
        *,
        on: str,
        merchant: str,
        amount_cents: int,
        direction: str = "outflow",
        category_id: str = "groceries",
    ) -> str:
        with self.vault.write() as conn:
            row, _ = Repos(conn, clock=self.clock).insert_transaction(
                NewTransaction(
                    account_id=account_id,
                    statement_id=statement_id,
                    tx_date=on,
                    post_date=on,
                    raw_description=f"{merchant} #{self._next()}",
                    normalized_merchant=merchant.lower(),
                    amount_cents=amount_cents,
                    dedupe_key=f"dk-{self._next()}",
                    direction=direction,
                    category_id=category_id,
                    categorization_source="rule",
                    needs_review=False,
                )
            )
        assert row is not None
        return row.tx_id


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def vault(tmp_path: Path, clock: FakeClock) -> Iterator[Vault]:
    v, _ = Vault.init_new(
        PaydarPaths(tmp_path / "home"), PASSPHRASE, kdf=KdfParams.TEST, clock=clock
    )
    v.unlock(PASSPHRASE)
    yield v
    if v.is_unlocked:
        v.lock()


@pytest.fixture
def seed(vault: Vault, clock: FakeClock) -> Seeder:
    return Seeder(vault, clock)
