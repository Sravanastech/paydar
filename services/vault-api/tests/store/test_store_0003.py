"""Tests for migration 0003 (people, tags, splits, budgets, goals, alerts) and its repos."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from paydar.crypto.envelope import KdfParams
from paydar.store.repos import (
    NewAccount,
    NewAlert,
    NewGoal,
    NewIngestionLog,
    NewPerson,
    NewStatement,
    NewTransaction,
    NewTransactionSplit,
    Repos,
)
from paydar.store.vault import Vault
from paydar_contracts.clock import FakeClock
from paydar_contracts.folder import PaydarPaths

_PASS = "vault-passphrase-0003"  # noqa: S105 - test fixture

_NEW_TABLES = (
    "people",
    "person_aliases",
    "account_holders",
    "tags",
    "transaction_tags",
    "transaction_splits",
    "budget_months",
    "settings",
    "goals",
    "goal_contributions",
    "alerts",
    "alert_rules",
)


def _new_vault(tmp_path: Path, clock: FakeClock) -> Vault:
    vault, _ = Vault.init_new(
        PaydarPaths(tmp_path / "vault_0003"), _PASS, kdf=KdfParams.TEST, clock=clock
    )
    vault.unlock(_PASS)
    return vault


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def vault(tmp_path: Path, clock: FakeClock) -> Iterator[Vault]:
    v = _new_vault(tmp_path, clock)
    yield v
    if v.is_unlocked:
        v.lock()


def _seed_account_statement_tx(repos: Repos) -> tuple[str, str, str]:
    acct = repos.create_account(
        NewAccount(
            display_label="Checking",
            institution_key="chase",
            account_class="asset",
            account_type="checking",
            last4="4242",
        )
    )
    sha = "b" * 64
    repos.upsert_ingestion_log(
        NewIngestionLog(
            file_sha256=sha,
            source_name_hint="nov.ofx",
            file_format="ofx",
            parser_id="ofx_v1",
            status="imported",
            lifecycle="imported",
        )
    )
    stmt = repos.create_statement(
        NewStatement(
            account_id=acct.account_id,
            file_sha256=sha,
            period_start="2026-11-01",
            period_end="2026-11-30",
            opening_balance_cents=10_000,
            closing_balance_cents=5_000,
            balance_source="statement",
        )
    )
    tx, _ = repos.insert_transaction(
        NewTransaction(
            account_id=acct.account_id,
            statement_id=stmt.statement_id,
            tx_date="2026-11-10",
            post_date="2026-11-10",
            raw_description="COSTCO WHSE",
            normalized_merchant="costco",
            amount_cents=-5_000,
            dedupe_key="dk-0003",
            direction="outflow",
            category_id="groceries",
            categorization_source="rule",
            needs_review=False,
        )
    )
    assert tx is not None
    return acct.account_id, stmt.statement_id, tx.tx_id


def _table_names(conn: sqlite3.Connection) -> set[str]:
    return {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _column_names(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})")}


# -- Migration --


def test_0003_applies_on_vault_with_0002_data(tmp_path: Path, clock: FakeClock) -> None:
    paths = PaydarPaths(tmp_path / "vault_0003")
    vault = _new_vault(tmp_path, clock)
    with vault.write() as conn:
        repos = Repos(conn, clock=clock)
        account_id, statement_id, tx_id = _seed_account_statement_tx(repos)
        repos.upsert_budget("groceries", 40_000)
        # Roll the schema back to a pre-0003 (0002) vault.
        for table in reversed(_NEW_TABLES):
            conn.execute(f"DROP TABLE {table}")
        conn.execute("ALTER TABLE statements DROP COLUMN holder_names_raw")
        conn.execute("ALTER TABLE category_budgets DROP COLUMN rollover")
        conn.execute("DELETE FROM schema_migrations WHERE version = 3")
        assert "people" not in _table_names(conn)
    vault.lock()

    reopened = Vault.open(paths, clock=clock)
    report = reopened.unlock(_PASS)
    assert report.migrations_applied == [3]
    assert report.integrity_ok is True
    assert report.chain_ok is True
    with reopened.read() as conn:
        repos = Repos(conn, clock=clock)
        assert set(_NEW_TABLES) <= _table_names(conn)
        assert "holder_names_raw" in _column_names(conn, "statements")
        assert "rollover" in _column_names(conn, "category_budgets")
        assert repos.get_account(account_id) is not None
        assert repos.get_statement(statement_id) is not None
        tx = repos.get_transaction(tx_id)
        assert tx is not None
        assert tx.amount_cents == -5_000
        budget = repos.get_budget("groceries")
        assert budget is not None
        assert budget.limit_cents == 40_000
        rollover = conn.execute(
            "SELECT rollover FROM category_budgets WHERE category_id = 'groceries'"
        ).fetchone()
        assert int(rollover[0]) == 0
        people = repos.list_people()
        assert [p.relationship for p in people] == ["self"]
    reopened.lock()


def test_init_seeds_single_self_person(vault: Vault) -> None:
    with vault.read() as conn:
        repos = Repos(conn)
        people = repos.list_people()
        assert len(people) == 1
        me = people[0]
        assert (me.relationship, me.display_name, me.include_in_totals) == ("self", "Me", True)
        assert repos.get_self_person() == me


def test_self_seed_is_idempotent_across_unlocks(tmp_path: Path, clock: FakeClock) -> None:
    vault = _new_vault(tmp_path, clock)
    vault.lock()
    reopened = Vault.open(PaydarPaths(tmp_path / "vault_0003"), clock=clock)
    reopened.unlock(_PASS)
    with reopened.read() as conn:
        assert len(Repos(conn).list_people()) == 1
    reopened.lock()


def test_second_self_rejected(vault: Vault) -> None:
    with vault.write() as conn:
        repos = Repos(conn)
        with pytest.raises(sqlite3.IntegrityError):
            repos.create_person(NewPerson(display_name="Also Me", relationship="self"))


# -- People, aliases, holders --


def test_people_aliases_and_account_holders_round_trip(vault: Vault, clock: FakeClock) -> None:
    with vault.write() as conn:
        repos = Repos(conn, clock=clock)
        account_id, _, _ = _seed_account_statement_tx(repos)
        spouse = repos.create_person(
            NewPerson(display_name="Sam", relationship="spouse", include_in_totals=False)
        )
        assert repos.get_person(spouse.person_id) == spouse
        assert {p.relationship for p in repos.list_people()} == {"self", "spouse"}

        updated = repos.update_person(
            spouse.person_id, display_name="Samira", include_in_totals=True
        )
        assert updated is not None
        assert (updated.display_name, updated.relationship, updated.include_in_totals) == (
            "Samira",
            "spouse",
            True,
        )
        assert repos.update_person("missing", display_name="x") is None

        with pytest.raises(sqlite3.IntegrityError):
            repos.create_person(NewPerson(display_name="Bad", relationship="cousin"))

        repos.add_person_alias("SAMIRA DOE", spouse.person_id)
        found = repos.find_person_by_alias("SAMIRA DOE")
        assert found is not None
        assert found.person_id == spouse.person_id
        assert repos.find_person_by_alias("NOBODY") is None

        me = repos.get_self_person()
        assert me is not None
        repos.link_account_holder(account_id, me.person_id, role="joint")
        repos.link_account_holder(account_id, spouse.person_id, role="joint")
        holders = repos.list_account_holders(account_id=account_id)
        assert {(h.person_id, h.role) for h in holders} == {
            (me.person_id, "joint"),
            (spouse.person_id, "joint"),
        }
        # Re-linking updates the role instead of duplicating.
        repos.link_account_holder(account_id, me.person_id, role="primary")
        roles = {h.person_id: h.role for h in repos.list_account_holders()}
        assert roles[me.person_id] == "primary"
        assert len(roles) == 2


# -- Tags & splits --


def test_tags_round_trip(vault: Vault, clock: FakeClock) -> None:
    with vault.write() as conn:
        repos = Repos(conn, clock=clock)
        _, _, tx_id = _seed_account_statement_tx(repos)
        trip = repos.create_tag("vacation")
        work = repos.create_tag("work")
        assert [t.name for t in repos.list_tags()] == ["vacation", "work"]
        with pytest.raises(sqlite3.IntegrityError):
            repos.create_tag("vacation")

        repos.tag_transaction(tx_id, trip.tag_id)
        repos.tag_transaction(tx_id, trip.tag_id)  # idempotent
        repos.tag_transaction(tx_id, work.tag_id)
        assert [t.name for t in repos.list_tags_for_transaction(tx_id)] == ["vacation", "work"]

        assert repos.untag_transaction(tx_id, work.tag_id) is True
        assert repos.untag_transaction(tx_id, work.tag_id) is False
        assert repos.list_tags_for_transaction(tx_id) == [trip]


def test_transaction_splits_replace_round_trip(vault: Vault, clock: FakeClock) -> None:
    with vault.write() as conn:
        repos = Repos(conn, clock=clock)
        _, _, tx_id = _seed_account_statement_tx(repos)
        assert repos.list_transaction_splits(tx_id) == []

        first = repos.replace_transaction_splits(
            tx_id,
            [
                NewTransactionSplit(category_id="groceries", amount_cents=-3_000),
                NewTransactionSplit(
                    category_id="restaurants_dining", amount_cents=-2_000, note="lunch"
                ),
            ],
        )
        assert sorted(s.amount_cents for s in first) == [-3_000, -2_000]

        second = repos.replace_transaction_splits(
            tx_id, [NewTransactionSplit(category_id="groceries", amount_cents=-5_000)]
        )
        assert repos.list_transaction_splits(tx_id) == second
        assert [(s.category_id, s.amount_cents, s.note) for s in second] == [
            ("groceries", -5_000, None)
        ]

        assert repos.replace_transaction_splits(tx_id, []) == []
        assert repos.list_transaction_splits(tx_id) == []


# -- Budget months & settings --


def test_budget_months_and_settings_round_trip(vault: Vault) -> None:
    with vault.write() as conn:
        repos = Repos(conn)
        assert repos.get_budget_month("groceries", "2026-12") is None
        row = repos.upsert_budget_month("groceries", "2026-12", 50_000)
        assert row.assigned_cents == 50_000
        repos.upsert_budget_month("groceries", "2026-12", 45_000)
        repos.upsert_budget_month("restaurants_dining", "2026-12", 10_000)
        repos.upsert_budget_month("restaurants_dining", "2027-01", 12_000)
        month = repos.list_budget_months("2026-12")
        assert [(m.category_id, m.assigned_cents) for m in month] == [
            ("groceries", 45_000),
            ("restaurants_dining", 10_000),
        ]
        with pytest.raises(sqlite3.IntegrityError):
            repos.upsert_budget_month("restaurants_dining", "2027-02", -1)

        assert repos.get_setting("budget_mode") is None
        repos.set_setting("budget_mode", "zero_based")
        repos.set_setting("budget_mode", "category")
        assert repos.get_setting("budget_mode") == "category"


# -- Goals --


def test_goals_and_contributions_round_trip(vault: Vault, clock: FakeClock) -> None:
    with vault.write() as conn:
        repos = Repos(conn, clock=clock)
        account_id, _, _ = _seed_account_statement_tx(repos)
        goal = repos.create_goal(
            NewGoal(
                name="Emergency fund",
                kind="savings",
                target_cents=1_000_000,
                target_date="2027-12-31",
                linked_account_id=account_id,
                monthly_contribution_cents=50_000,
            )
        )
        assert goal.archived is False
        assert repos.get_goal(goal.goal_id) == goal
        assert repos.list_goals() == [goal]

        updated = repos.update_goal(
            goal.goal_id,
            NewGoal(name="Rainy day", kind="sinking_fund", target_cents=500_000),
        )
        assert updated is not None
        assert (updated.name, updated.kind, updated.target_cents) == (
            "Rainy day",
            "sinking_fund",
            500_000,
        )
        assert updated.linked_account_id is None
        assert updated.created_at == goal.created_at
        assert repos.update_goal("missing", NewGoal("x", "savings", 1)) is None

        with pytest.raises(sqlite3.IntegrityError):
            repos.create_goal(NewGoal(name="Zero", kind="savings", target_cents=0))

        repos.upsert_goal_contribution(goal.goal_id, "2026-12", 20_000)
        repos.upsert_goal_contribution(goal.goal_id, "2026-12", 25_000)
        repos.upsert_goal_contribution(goal.goal_id, "2026-11", 10_000)
        assert [(c.month, c.amount_cents) for c in repos.list_goal_contributions(goal.goal_id)] == [
            ("2026-11", 10_000),
            ("2026-12", 25_000),
        ]

        assert repos.archive_goal(goal.goal_id) is True
        assert repos.list_goals() == []
        archived = repos.list_goals(include_archived=True)
        assert len(archived) == 1
        assert archived[0].archived is True


# -- Alerts & alert rules --


def test_alerts_and_rules_round_trip(vault: Vault, clock: FakeClock) -> None:
    with vault.write() as conn:
        repos = Repos(conn, clock=clock)
        first = repos.insert_alert_if_new(
            NewAlert(kind="budget_exceeded", severity="warn", dedupe_key="be:groceries:2026-12")
        )
        assert first is not None
        assert (
            repos.insert_alert_if_new(
                NewAlert(kind="budget_exceeded", severity="warn", dedupe_key="be:groceries:2026-12")
            )
            is None
        )
        second = repos.insert_alert_if_new(
            NewAlert(
                kind="large_tx",
                severity="info",
                dedupe_key="ltx:abc",
                ref_id="abc",
            )
        )
        assert second is not None
        assert {a.alert_id for a in repos.list_unread_alerts()} == {
            first.alert_id,
            second.alert_id,
        }

        assert repos.mark_alert_read(first.alert_id) is True
        assert repos.dismiss_alert(second.alert_id) is True
        assert repos.list_unread_alerts() == []
        assert repos.mark_alert_read("missing") is False
        assert repos.dismiss_alert("missing") is False

        with pytest.raises(sqlite3.IntegrityError):
            repos.insert_alert_if_new(NewAlert(kind="x", severity="loud", dedupe_key="bad"))

        assert repos.get_alert_rule("large_tx") is None
        rule = repos.set_alert_rule("large_tx", enabled=True, threshold_cents=50_000)
        assert (rule.kind, rule.enabled, rule.threshold_cents) == ("large_tx", True, 50_000)
        repos.set_alert_rule("large_tx", enabled=False)
        saved = repos.get_alert_rule("large_tx")
        assert saved is not None
        assert (saved.enabled, saved.threshold_cents) == (False, None)
