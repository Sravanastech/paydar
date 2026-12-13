"""Monthly budgets: splits, rollover carry, zero-based ready-to-assign, mode switching."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from paydar.advisor.budgets import (
    BudgetMonthView,
    assign_budget_month,
    compute_budget_month,
    get_budget_mode,
    set_budget_mode,
    set_budget_rollover,
    set_transaction_splits,
)
from paydar.advisor.planner import upsert_budget
from paydar.crypto.envelope import KdfParams
from paydar.ledger.models import SplitError
from paydar.store.repos import (
    NewAccount,
    NewIngestionLog,
    NewStatement,
    NewTransaction,
    NewTransactionSplit,
    Repos,
)
from paydar.store.vault import Vault
from paydar_contracts.folder import PaydarPaths

_PASS = "budget-passphrase-123!"  # noqa: S105
_OCT = date(2026, 10, 1)


def _vault(tmp_path: Path) -> Vault:
    paths = PaydarPaths(tmp_path / "home")
    vault, _ = Vault.init_new(paths, _PASS, kdf=KdfParams.TEST)
    vault.unlock(_PASS)
    with vault.write() as conn:
        repos = Repos(conn)
        repos.create_account(
            NewAccount(
                account_id="acct_chk",
                display_label="Checking",
                institution_key="chase",
                account_class="asset",
                account_type="checking",
            )
        )
        repos.upsert_ingestion_log(
            NewIngestionLog(file_sha256="sha_chk", source_name_hint="chk.ofx", status="imported")
        )
        repos.create_statement(
            NewStatement(
                statement_id="stmt_chk",
                account_id="acct_chk",
                file_sha256="sha_chk",
                period_start="2026-09-01",
                period_end="2026-11-30",
            )
        )
    return vault


def _tx(  # noqa: PLR0913
    vault: Vault,
    tx_id: str,
    tx_date: str,
    amount_cents: int,
    category_id: str,
    *,
    direction: str = "outflow",
    transfer_status: str = "n_a",
) -> None:
    with vault.write() as conn:
        Repos(conn).insert_transactions(
            [
                NewTransaction(
                    tx_id=tx_id,
                    account_id="acct_chk",
                    statement_id="stmt_chk",
                    tx_date=tx_date,
                    post_date=tx_date,
                    raw_description=tx_id.upper(),
                    normalized_merchant=tx_id.upper(),
                    amount_cents=amount_cents,
                    dedupe_key=f"d_{tx_id}",
                    category_id=category_id,
                    direction=direction,
                    transfer_status=transfer_status,
                    categorization_source="user",
                    needs_review=False,
                )
            ]
        )


def _row(view: BudgetMonthView, category_id: str) -> tuple[int, int, int, int]:
    for item in view.categories:
        if item.category_id == category_id:
            return item.assigned_cents, item.carry_cents, item.spent_cents, item.available_cents
    raise AssertionError(f"{category_id} not in budget month view")


def test_rollover_carries_unspent(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    upsert_budget(vault, "groceries", 50_000)
    set_budget_rollover(vault, "groceries", rollover=True, today=_OCT)
    _tx(vault, "g_oct", "2026-10-10", -30_000, "groceries")
    _tx(vault, "g_nov", "2026-11-10", -10_000, "groceries")

    oct_view = compute_budget_month(vault, "2026-10")
    assert _row(oct_view, "groceries") == (50_000, 0, 30_000, 20_000)
    nov_view = compute_budget_month(vault, "2026-11")
    # assigned 500 + carry 200 - spent 100 = 600
    assert _row(nov_view, "groceries") == (50_000, 20_000, 10_000, 60_000)


def test_rollover_carries_overspend_negative(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    upsert_budget(vault, "restaurants_dining", 20_000)
    set_budget_rollover(vault, "restaurants_dining", rollover=True, today=_OCT)
    _tx(vault, "d_oct", "2026-10-10", -25_000, "restaurants_dining")

    nov_view = compute_budget_month(vault, "2026-11")
    assert _row(nov_view, "restaurants_dining") == (20_000, -5_000, 0, 15_000)


def test_non_rollover_resets_monthly(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    upsert_budget(vault, "groceries", 50_000)
    _tx(vault, "g_oct", "2026-10-10", -30_000, "groceries")
    _tx(vault, "g_oct2", "2026-10-12", -40_000, "groceries")

    oct_view = compute_budget_month(vault, "2026-10")
    assert _row(oct_view, "groceries") == (50_000, 0, 70_000, -20_000)
    nov_view = compute_budget_month(vault, "2026-11")
    assert _row(nov_view, "groceries") == (50_000, 0, 0, 50_000)


def test_month_assignment_overrides_default_limit(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    upsert_budget(vault, "groceries", 50_000)
    assign_budget_month(vault, "groceries", "2026-11", 65_000)
    assert _row(compute_budget_month(vault, "2026-11"), "groceries")[0] == 65_000
    assert _row(compute_budget_month(vault, "2026-10"), "groceries")[0] == 50_000
    with pytest.raises(ValueError, match="month"):
        compute_budget_month(vault, "2026-13")
    with pytest.raises(ValueError, match="assigned_cents"):
        assign_budget_month(vault, "groceries", "2026-11", -1)


def test_budget_spend_uses_split_categories(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    upsert_budget(vault, "groceries", 50_000)
    upsert_budget(vault, "restaurants_dining", 20_000)
    upsert_budget(vault, "shopping_lifestyle", 10_000)
    _tx(vault, "costco", "2026-11-04", -12_000, "shopping_lifestyle")
    set_transaction_splits(
        vault,
        "costco",
        [
            NewTransactionSplit(category_id="groceries", amount_cents=-9_000),
            NewTransactionSplit(category_id="restaurants_dining", amount_cents=-3_000),
        ],
    )

    view = compute_budget_month(vault, "2026-11")
    assert _row(view, "groceries")[2] == 9_000
    assert _row(view, "restaurants_dining")[2] == 3_000
    assert _row(view, "shopping_lifestyle")[2] == 0

    with pytest.raises(SplitError):
        set_transaction_splits(
            vault,
            "costco",
            [
                NewTransactionSplit(category_id="groceries", amount_cents=-9_000),
                NewTransactionSplit(category_id="restaurants_dining", amount_cents=-2_999),
            ],
        )
    # Clearing splits restores the parent category.
    set_transaction_splits(vault, "costco", [])
    assert _row(compute_budget_month(vault, "2026-11"), "shopping_lifestyle")[2] == 12_000


def test_ready_to_assign_equals_income_minus_assigned(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    set_budget_mode(vault, "zero_based")
    _tx(vault, "pay", "2026-11-01", 400_000, "income_paycheck", direction="inflow")
    _tx(vault, "rent", "2026-11-02", -150_000, "housing_rent")
    assign_budget_month(vault, "housing_rent", "2026-11", 150_000)
    assign_budget_month(vault, "groceries", "2026-11", 60_000)

    view = compute_budget_month(vault, "2026-11")
    assert view.mode == "zero_based"
    assert view.income_cents == 400_000
    assert view.ready_to_assign_cents == 400_000 - 150_000 - 60_000


def test_ready_to_assign_carries_unassigned_from_earlier_months(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    set_budget_mode(vault, "zero_based")
    _tx(vault, "pay_oct", "2026-10-01", 300_000, "income_paycheck", direction="inflow")
    assign_budget_month(vault, "groceries", "2026-10", 100_000)
    _tx(vault, "pay_nov", "2026-11-01", 300_000, "income_paycheck", direction="inflow")
    assign_budget_month(vault, "groceries", "2026-11", 450_000)

    # Oct leaves 200_000 unassigned; Nov: 300_000 + 200_000 - 450_000.
    assert compute_budget_month(vault, "2026-11").ready_to_assign_cents == 50_000


def test_mode_switch_preserves_assignments(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    assert get_budget_mode(vault) == "category"
    upsert_budget(vault, "groceries", 50_000)
    set_budget_rollover(vault, "groceries", rollover=True)
    assign_budget_month(vault, "groceries", "2026-11", 70_000)
    before = compute_budget_month(vault, "2026-11")
    assert before.ready_to_assign_cents is None

    set_budget_mode(vault, "zero_based")
    middle = compute_budget_month(vault, "2026-11")
    set_budget_mode(vault, "category")
    after = compute_budget_month(vault, "2026-11")

    assert get_budget_mode(vault) == "category"
    assert middle.ready_to_assign_cents is not None
    assert middle.categories == before.categories == after.categories
    with pytest.raises(ValueError, match="mode"):
        set_budget_mode(vault, "envelopes")


def test_transfers_never_count_as_budget_spend(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    upsert_budget(vault, "internal_transfer", 10_000)
    upsert_budget(vault, "groceries", 10_000)
    # Card payment / transfer to savings, both as transfer direction and transfer category.
    _tx(vault, "cc_pay", "2026-11-03", -80_000, "internal_transfer", direction="transfer")
    _tx(vault, "to_sav", "2026-11-04", -20_000, "groceries", direction="transfer")
    _tx(vault, "xfer_cat", "2026-11-05", -5_000, "internal_transfer")

    view = compute_budget_month(vault, "2026-11")
    assert _row(view, "internal_transfer")[2] == 0
    assert _row(view, "groceries")[2] == 0


# --- Wave 1 integration: splits/people reach every aggregate; alerts use the month view ---


def _split_costco(vault: Vault) -> None:
    _tx(vault, "costco", "2026-11-04", -12_000, "shopping_lifestyle")
    set_transaction_splits(
        vault,
        "costco",
        [
            NewTransactionSplit(category_id="groceries", amount_cents=-9_000),
            NewTransactionSplit(category_id="restaurants_dining", amount_cents=-3_000),
        ],
    )


def test_dashboard_cashflow_uses_split_categories(tmp_path: Path) -> None:
    from paydar.insights.safe_to_spend import compute_dashboard_insights  # noqa: PLC0415

    vault = _vault(tmp_path)
    _split_costco(vault)
    report = compute_dashboard_insights(vault, period="2026-11")
    spend = {c.category_id: c.net_spend_cents for c in report.by_category}
    assert spend.get("groceries") == 9_000
    assert spend.get("restaurants_dining") == 3_000
    assert "shopping_lifestyle" not in spend


def test_budgets_report_uses_split_categories(tmp_path: Path) -> None:
    from paydar.advisor.planner import get_budgets_report  # noqa: PLC0415

    vault = _vault(tmp_path)
    upsert_budget(vault, "groceries", 50_000)
    _split_costco(vault)
    rows = {r["category_id"]: r for r in get_budgets_report(vault, period="2026-11")}
    assert rows["groceries"]["spent_cents"] == 9_000


def test_budget_exceeded_alert_respects_rollover_carry(tmp_path: Path) -> None:
    from paydar.advisor.budgets import set_budget_rollover  # noqa: PLC0415
    from paydar.insights.alerts import generate_alert_candidates  # noqa: PLC0415

    vault = _vault(tmp_path)
    upsert_budget(vault, "groceries", 10_000)
    set_budget_rollover(vault, "groceries", rollover=True, today=_OCT)
    _tx(vault, "oct_small", "2026-10-03", -1_000, "groceries")  # carry 9_000 into November
    _tx(vault, "nov_big", "2026-11-05", -15_000, "groceries")  # available = 10_000 + 9_000 - 15_000
    kinds = {(a.kind, a.ref_id) for a in generate_alert_candidates(vault, today=date(2026, 11, 20))}
    assert ("budget_exceeded", "groceries") not in kinds

    _tx(vault, "nov_more", "2026-11-06", -5_000, "groceries")  # now available is -1_000
    kinds = {(a.kind, a.ref_id) for a in generate_alert_candidates(vault, today=date(2026, 11, 20))}
    assert ("budget_exceeded", "groceries") in kinds


def test_month_view_excludes_people_left_out_of_totals(tmp_path: Path) -> None:
    from paydar.store.repos import NewPerson  # noqa: PLC0415

    vault = _vault(tmp_path)
    upsert_budget(vault, "groceries", 50_000)
    _tx(vault, "groc", "2026-11-04", -4_000, "groceries")
    with vault.write() as conn:
        repos = Repos(conn)
        other = repos.create_person(
            NewPerson(display_name="Sample Parent", relationship="parent", include_in_totals=False)
        )
        repos.link_account_holder("acct_chk", other.person_id, role="primary")
    assert _row(compute_budget_month(vault, "2026-11"), "groceries")[2] == 0


# --- Review follow-ups: carry starts when rollover is enabled / when assigning began ---


def test_rollover_ignores_history_before_rollover_enabled(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    upsert_budget(vault, "groceries", 50_000)
    # 24 months of imported history, each month underspent by 40_000.
    for i in range(24):
        year, mon = divmod(2024 * 12 + 11 + i, 12)  # 2024-12 .. 2026-11
        _tx(vault, f"g_{i}", f"{year:04d}-{mon + 1:02d}-10", -10_000, "groceries")
    set_budget_rollover(vault, "groceries", rollover=True, today=date(2026, 12, 12))

    view = compute_budget_month(vault, "2026-12")
    assert _row(view, "groceries") == (50_000, 0, 0, 50_000)
    # A past month never shows phantom carry either.
    assert _row(compute_budget_month(vault, "2026-11"), "groceries")[1] == 0


def test_rollover_accrues_after_start(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    upsert_budget(vault, "groceries", 50_000)
    _tx(vault, "g_sep", "2026-09-10", -10_000, "groceries")  # before start: no carry
    set_budget_rollover(vault, "groceries", rollover=True, today=date(2026, 10, 5))
    _tx(vault, "g_oct", "2026-10-10", -30_000, "groceries")
    _tx(vault, "g_nov", "2026-11-10", -10_000, "groceries")

    assert _row(compute_budget_month(vault, "2026-10"), "groceries") == (50_000, 0, 30_000, 20_000)
    assert _row(compute_budget_month(vault, "2026-11"), "groceries") == (
        50_000,
        20_000,
        10_000,
        60_000,
    )


def test_rollover_carry_starts_at_first_assignment_month(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    upsert_budget(vault, "groceries", 50_000)
    set_budget_rollover(vault, "groceries", rollover=True, today=date(2026, 9, 1))
    _tx(vault, "g_sep", "2026-09-10", -10_000, "groceries")
    assign_budget_month(vault, "groceries", "2026-10", 40_000)
    _tx(vault, "g_oct", "2026-10-10", -30_000, "groceries")
    # Carry starts at 2026-10 (first budget_months row), not 2026-09.
    assert _row(compute_budget_month(vault, "2026-11"), "groceries")[1] == 10_000


def test_ready_to_assign_ignores_months_before_first_assignment(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    set_budget_mode(vault, "zero_based")
    for i, mon in enumerate(("2026-06", "2026-07", "2026-08", "2026-09")):
        _tx(vault, f"pay_{i}", f"{mon}-01", 300_000, "income_paycheck", direction="inflow")
    _tx(vault, "pay_oct", "2026-10-01", 300_000, "income_paycheck", direction="inflow")
    assign_budget_month(vault, "groceries", "2026-10", 100_000)

    assert compute_budget_month(vault, "2026-10").ready_to_assign_cents == 200_000


def test_ready_to_assign_without_assignments_uses_current_month_only(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    set_budget_mode(vault, "zero_based")
    _tx(vault, "pay_oct", "2026-10-01", 300_000, "income_paycheck", direction="inflow")
    _tx(vault, "pay_nov", "2026-11-01", 100_000, "income_paycheck", direction="inflow")
    assert compute_budget_month(vault, "2026-11").ready_to_assign_cents == 100_000


def test_rollover_null_start_means_no_history_carry(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    upsert_budget(vault, "groceries", 50_000)
    _tx(vault, "g_oct", "2026-10-10", -10_000, "groceries")
    with vault.write() as conn:  # an existing vault: rollover on, no recorded start month
        conn.execute("UPDATE category_budgets SET rollover = 1, rollover_start_month = NULL")
    assert _row(compute_budget_month(vault, "2026-11"), "groceries")[1] == 0


def test_ready_to_assign_absorbs_non_rollover_overspend(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    set_budget_mode(vault, "zero_based")
    _tx(vault, "pay_oct", "2026-10-01", 100_000, "income_paycheck", direction="inflow")
    assign_budget_month(vault, "groceries", "2026-10", 50_000)
    _tx(vault, "g_oct", "2026-10-10", -90_000, "groceries")
    assign_budget_month(vault, "groceries", "2026-11", 0)

    assert compute_budget_month(vault, "2026-10").ready_to_assign_cents == 50_000
    # Nov carry: 100_000 - 50_000 unassigned, minus the 40_000 October overspend.
    assert compute_budget_month(vault, "2026-11").ready_to_assign_cents == 10_000


def test_cashflow_breakdown_honours_income_splits(tmp_path: Path) -> None:
    from paydar.insights.safe_to_spend import compute_dashboard_insights  # noqa: PLC0415

    vault = _vault(tmp_path)
    _tx(vault, "pay", "2026-11-01", 100_000, "income_side_hustle", direction="inflow")
    set_transaction_splits(
        vault,
        "pay",
        [
            NewTransactionSplit(category_id="income_paycheck", amount_cents=60_000),
            NewTransactionSplit(category_id="groceries", amount_cents=40_000),
        ],
    )
    report = compute_dashboard_insights(vault, period="2026-11")
    assert report.income_cents == 60_000
    assert report.breakdown.salary_cents == 60_000
    assert report.breakdown.salary_cents + report.breakdown.other_income_cents == (
        report.income_cents
    )


def test_outbound_buckets_use_splits_and_skip_excluded_dates(tmp_path: Path) -> None:
    from paydar.advisor.privacy import build_outbound_payload  # noqa: PLC0415
    from paydar.store.repos import NewPerson  # noqa: PLC0415

    vault = _vault(tmp_path)
    for i in range(3):
        _tx(vault, f"costco{i}", f"2026-11-0{i + 1}", -12_000, "shopping_lifestyle")
        set_transaction_splits(
            vault,
            f"costco{i}",
            [
                NewTransactionSplit(category_id="groceries", amount_cents=-11_000),
                NewTransactionSplit(category_id="restaurants_dining", amount_cents=-1_000),
            ],
        )
    with vault.write() as conn:  # a parent's account, left out of totals, with a later date
        repos = Repos(conn)
        repos.create_account(
            NewAccount(
                account_id="acct_parent",
                display_label="Parent",
                institution_key="chase",
                account_class="asset",
                account_type="checking",
            )
        )
        repos.create_statement(
            NewStatement(
                statement_id="stmt_parent",
                account_id="acct_parent",
                file_sha256="sha_chk",
                period_start="2026-12-01",
                period_end="2026-12-31",
            )
        )
        repos.insert_transactions(
            [
                NewTransaction(
                    tx_id="parent_tx",
                    account_id="acct_parent",
                    statement_id="stmt_parent",
                    tx_date="2026-12-20",
                    post_date="2026-12-20",
                    raw_description="X",
                    normalized_merchant="X",
                    amount_cents=-5_000,
                    dedupe_key="d_parent",
                    category_id="groceries",
                    direction="outflow",
                    needs_review=False,
                )
            ]
        )
        parent = repos.create_person(
            NewPerson(display_name="Sample Parent", relationship="parent", include_in_totals=False)
        )
        repos.link_account_holder("acct_parent", parent.person_id, role="primary")

    payload, _ = build_outbound_payload(vault)
    cats = {b.category_id for b in payload.categories}
    assert "groceries" in cats
    assert "shopping_lifestyle" not in cats
