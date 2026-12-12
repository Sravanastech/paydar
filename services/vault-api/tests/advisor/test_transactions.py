"""Tests for transactions ledger search, inline edit, and formula-safe CSV export."""

from __future__ import annotations

import csv
import json
import stat
from datetime import UTC, datetime
from pathlib import Path

import pytest
from paydar.advisor.transactions import (
    export_transactions_csv,
    query_transactions,
    update_transaction,
)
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

_FAST_KDF = KdfParams.TEST


def _new_vault(tmp_path: Path) -> tuple[Vault, PaydarPaths]:
    paths = PaydarPaths(tmp_path / "paydar_vault")
    vault, _ = Vault.init_new(paths, "tx-passphrase-123!", kdf=_FAST_KDF)
    vault.unlock("tx-passphrase-123!")
    return vault, paths


def _seed_ledger(vault: Vault) -> None:
    with vault.write() as conn:
        repos = Repos(conn)
        repos.create_account(
            NewAccount(
                account_id="acct_chk",
                display_label="Chase Checking",
                institution_key="chase",
                account_class="asset",
                account_type="checking",
            )
        )
        repos.create_account(
            NewAccount(
                account_id="acct_cc",
                display_label="Amex Gold",
                institution_key="amex",
                account_class="liability",
                account_type="credit_card",
            )
        )
        repos.upsert_ingestion_log(
            NewIngestionLog(file_sha256="sha_chk", source_name_hint="chk.ofx", status="imported")
        )
        repos.upsert_ingestion_log(
            NewIngestionLog(file_sha256="sha_cc", source_name_hint="cc.ofx", status="imported")
        )
        repos.create_statement(
            NewStatement(
                statement_id="stmt_chk",
                account_id="acct_chk",
                file_sha256="sha_chk",
                period_start="2026-10-01",
                period_end="2026-11-30",
            )
        )
        repos.create_statement(
            NewStatement(
                statement_id="stmt_cc",
                account_id="acct_cc",
                file_sha256="sha_cc",
                period_start="2026-10-01",
                period_end="2026-11-30",
            )
        )
        repos.insert_transactions(
            [
                NewTransaction(
                    tx_id="tx_paycheck",
                    account_id="acct_chk",
                    statement_id="stmt_chk",
                    tx_date="2026-10-15",
                    post_date="2026-10-15",
                    raw_description="ACME CORP DIRECT DEPOSIT",
                    normalized_merchant="ACME CORP",
                    amount_cents=350_000,
                    dedupe_key="d_pay",
                    category_id="income_paycheck",
                    direction="inflow",
                    categorization_source="system_rule",
                    needs_review=False,
                    note="October biweekly payroll",
                ),
                NewTransaction(
                    tx_id="tx_groceries",
                    account_id="acct_cc",
                    statement_id="stmt_cc",
                    tx_date="2026-10-20",
                    post_date="2026-10-21",
                    raw_description="WHOLE FOODS MARKET #102",
                    normalized_merchant="WHOLE FOODS",
                    amount_cents=12_550,
                    dedupe_key="d_wf",
                    category_id="groceries",
                    direction="outflow",
                    categorization_source="system_rule",
                    needs_review=False,
                    note="Weekly produce run",
                ),
                NewTransaction(
                    tx_id="tx_coffee_1",
                    account_id="acct_cc",
                    statement_id="stmt_cc",
                    tx_date="2026-11-02",
                    post_date="2026-11-03",
                    raw_description="BLUE BOTTLE ROASTERS SF",
                    normalized_merchant="BLUE BOTTLE",
                    amount_cents=850,
                    dedupe_key="d_bb_1",
                    category_id="uncategorized",
                    direction="outflow",
                    categorization_source="uncategorized",
                    needs_review=True,
                    review_reason="uncategorized",
                ),
                NewTransaction(
                    tx_id="tx_coffee_2",
                    account_id="acct_cc",
                    statement_id="stmt_cc",
                    tx_date="2026-11-05",
                    post_date="2026-11-06",
                    raw_description="BLUE BOTTLE COFFEE OAKLAND",
                    normalized_merchant="BLUE BOTTLE",
                    amount_cents=950,
                    dedupe_key="d_bb_2",
                    category_id="uncategorized",
                    direction="outflow",
                    categorization_source="uncategorized",
                    needs_review=True,
                    review_reason="uncategorized",
                ),
            ]
        )


def test_query_transactions_filters_and_computes_exact_user_cents(tmp_path: Path) -> None:
    vault, _ = _new_vault(tmp_path)
    _seed_ledger(vault)

    # Full list sorted by (tx_date DESC, post_date DESC, tx_id DESC)
    all_page = query_transactions(vault)
    assert all_page.total_count == 4
    assert [t.tx_id for t in all_page.items] == [
        "tx_coffee_2",
        "tx_coffee_1",
        "tx_groceries",
        "tx_paycheck",
    ]
    # Asset +350000, Liability purchases become negative: -12550 - 850 - 950 = -14350 -> net 335650
    assert all_page.filtered_net_cents == 335_650
    assert isinstance(all_page.filtered_net_cents, int)

    # Case-insensitive search across merchant, raw_description, and note
    by_merchant = query_transactions(vault, q="whole foods")
    assert [t.tx_id for t in by_merchant.items] == ["tx_groceries"]
    assert by_merchant.items[0].user_amount_cents == -12_550
    assert by_merchant.items[0].account_label == "Amex Gold"
    assert by_merchant.items[0].category_name == "Groceries"

    by_desc = query_transactions(vault, q="oakland")
    assert [t.tx_id for t in by_desc.items] == ["tx_coffee_2"]

    by_note = query_transactions(vault, q="PRODUCE")
    assert [t.tx_id for t in by_note.items] == ["tx_groceries"]

    # Filter by account_id, category_id, period, direction
    by_account = query_transactions(vault, account_id="acct_chk")
    assert [t.tx_id for t in by_account.items] == ["tx_paycheck"]
    assert by_account.filtered_net_cents == 350_000

    by_category = query_transactions(vault, category_id="groceries")
    assert [t.tx_id for t in by_category.items] == ["tx_groceries"]

    by_period = query_transactions(vault, period="2026-10")
    assert [t.tx_id for t in by_period.items] == ["tx_groceries", "tx_paycheck"]
    assert by_period.filtered_net_cents == 350_000 - 12_550

    by_direction = query_transactions(vault, direction="inflow")
    assert [t.tx_id for t in by_direction.items] == ["tx_paycheck"]

    # Pagination preserves total_count and filtered_net_cents across full match set
    paged = query_transactions(vault, limit=2, offset=1)
    assert paged.total_count == 4
    assert paged.filtered_net_cents == 335_650
    assert [t.tx_id for t in paged.items] == ["tx_coffee_1", "tx_groceries"]


def test_update_transaction_updates_fields_creates_rule_and_audits_without_pii(
    tmp_path: Path,
) -> None:
    vault, _ = _new_vault(tmp_path)
    _seed_ledger(vault)

    private_note = "Client dinner with Alice at private venue"
    updated, rule_id, retro_count = update_transaction(
        vault,
        "tx_coffee_1",
        category_id="coffee_bars",
        note=private_note,
        is_reimbursable=True,
        create_rule=True,
    )

    assert updated.tx_id == "tx_coffee_1"
    assert updated.category_id == "coffee_bars"
    assert updated.needs_review is False
    assert updated.is_reimbursable is True
    assert updated.note == private_note
    assert rule_id is not None
    assert retro_count == 1

    # Retroactive categorization updated tx_coffee_2 as well
    page = query_transactions(vault, category_id="coffee_bars")
    assert {t.tx_id for t in page.items} == {"tx_coffee_1", "tx_coffee_2"}

    # Audit log contains tx_updated with tx_id/category_id and NEVER logs note text
    with vault.read() as conn:
        events = Repos(conn).list_audit_events(limit=50)
    tx_updated_events = [e for e in events if e.event_type == "tx_updated"]
    assert len(tx_updated_events) == 1
    payload = json.loads(tx_updated_events[0].payload_json)
    assert payload["tx_id"] == "tx_coffee_1"
    assert payload["category_id"] == "coffee_bars"
    assert private_note not in tx_updated_events[0].payload_json
    assert "Alice" not in tx_updated_events[0].payload_json
    assert vault.verify_chain() == (True, None)


def test_update_transaction_rejects_container_unknown_and_oversized_note(tmp_path: Path) -> None:
    vault, _ = _new_vault(tmp_path)
    _seed_ledger(vault)

    # Container category rejected
    with pytest.raises(ValueError, match="container"):
        update_transaction(vault, "tx_coffee_1", category_id="travel")

    # Unknown category rejected
    with pytest.raises(ValueError, match="Unknown category"):
        update_transaction(vault, "tx_coffee_1", category_id="does_not_exist")

    # Note > 500 chars rejected
    with pytest.raises(ValueError, match="500"):
        update_transaction(vault, "tx_coffee_1", note="x" * 501)

    # Unknown transaction rejected
    with pytest.raises(KeyError, match="Transaction not found"):
        update_transaction(vault, "tx_missing", note="hello")


def test_export_transactions_csv_writes_0600_neutralizes_formulas_and_audits(
    tmp_path: Path,
) -> None:
    vault, paths = _new_vault(tmp_path)
    _seed_ledger(vault)

    # Insert a transaction containing spreadsheet formula payloads in text fields
    with vault.write() as conn:
        repos = Repos(conn)
        repos.insert_transaction(
            NewTransaction(
                tx_id="tx_evil",
                account_id="acct_cc",
                statement_id="stmt_cc",
                tx_date="2026-11-10",
                post_date="2026-11-10",
                raw_description="=cmd|'/C calc'!A0",
                normalized_merchant="+SUM(A1:A2)",
                amount_cents=4_250,
                dedupe_key="d_evil",
                category_id="shopping_lifestyle",
                direction="outflow",
                categorization_source="user",
                needs_review=False,
                is_reimbursable=True,
                note='@HYPERLINK("http://evil")',
            )
        )

    clock = FakeClock(datetime(2026, 11, 25, 14, 30, 5, tzinfo=UTC))
    export_path, count = export_transactions_csv(vault, paths, period="2026-11", clock=clock)

    assert count == 3
    assert export_path == paths.exports / "paydar-export-20261125T143005Z.csv"
    assert export_path.resolve().parent == paths.exports.resolve()
    assert stat.S_IMODE(export_path.stat().st_mode) == 0o600

    with export_path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))

    assert len(rows) == 3
    evil_row = rows[0]
    assert evil_row["tx_date"] == "2026-11-10"
    assert evil_row["description"] == "'=cmd|'/C calc'!A0"
    assert evil_row["merchant"] == "'+SUM(A1:A2)"
    assert evil_row["note"] == '\'@HYPERLINK("http://evil")'
    # Numeric amount_usd is exact signed decimal USD, not prefixed with a quote
    assert evil_row["amount_usd"] == "-42.50"
    assert evil_row["reimbursable"] == "true"

    with vault.read() as conn:
        events = Repos(conn).list_audit_events(limit=50)
    export_events = [e for e in events if e.event_type == "export_created"]
    assert len(export_events) == 1
    assert json.loads(export_events[0].payload_json) == {"row_count": 3}
    assert vault.verify_chain() == (True, None)


def test_tag_filter_in_transactions_search(tmp_path: Path) -> None:
    vault, _ = _new_vault(tmp_path)
    _seed_ledger(vault)
    with vault.write() as conn:
        repos = Repos(conn)
        trip = repos.create_tag("Vacation 2026")
        work = repos.create_tag("work")
    update_transaction(vault, "tx_coffee_1", tag_ids=[trip.tag_id, work.tag_id])
    update_transaction(vault, "tx_groceries", tag_ids=[trip.tag_id])

    by_id = query_transactions(vault, tag=trip.tag_id)
    assert [t.tx_id for t in by_id.items] == ["tx_coffee_1", "tx_groceries"]
    by_name = query_transactions(vault, tag="WORK")
    assert [t.tx_id for t in by_name.items] == ["tx_coffee_1"]
    assert by_name.items[0].tags == ("Vacation 2026", "work")
    assert query_transactions(vault, tag="nope").total_count == 0

    # Replacing the tag set drops the old tag; an unknown tag id is rejected.
    update_transaction(vault, "tx_coffee_1", tag_ids=[work.tag_id])
    assert [t.tx_id for t in query_transactions(vault, tag=trip.tag_id).items] == ["tx_groceries"]
    with pytest.raises(KeyError):
        update_transaction(vault, "tx_coffee_1", tag_ids=["missing"])


def test_csv_export_includes_tags_and_notes_formula_safe(tmp_path: Path) -> None:
    vault, paths = _new_vault(tmp_path)
    _seed_ledger(vault)
    with vault.write() as conn:
        evil = Repos(conn).create_tag("=HYPERLINK(1)")
        plain = Repos(conn).create_tag("trip")
    update_transaction(vault, "tx_coffee_2", note="+1 cup", tag_ids=[evil.tag_id, plain.tag_id])

    clock = FakeClock(datetime(2026, 11, 25, 14, 30, 5, tzinfo=UTC))
    export_path, _ = export_transactions_csv(vault, paths, period="2026-11", clock=clock)
    with export_path.open("r", encoding="utf-8", newline="") as handle:
        rows = {r["description"]: r for r in csv.DictReader(handle)}

    row = rows["BLUE BOTTLE COFFEE OAKLAND"]
    assert row["note"] == "'+1 cup"
    assert row["tags"] == "'=HYPERLINK(1); trip"
    assert rows["BLUE BOTTLE ROASTERS SF"]["tags"] == ""
