"""Tests for Financial Advisor Pro Planner (net worth, subscriptions, debt, budgets, local Q&A)."""

from __future__ import annotations

from pathlib import Path

import pytest
from paydar.advisor.engine import compute_financial_health
from paydar.advisor.planner import (
    DebtInput,
    answer_local_question,
    compare_debt_strategies,
    compute_net_worth,
    compute_subscriptions_audit,
    get_budgets_report,
    list_debt_inputs_from_vault,
    monthly_gross_cents,
    monthly_pretax_savings_cents,
    upsert_budget,
)
from paydar.crypto.envelope import KdfParams
from paydar.store.repos import (
    NewAccount,
    NewIngestionLog,
    NewManualBalance,
    NewStatement,
    NewTransaction,
    PayrollProfileRow,
    Repos,
    UpsertPayrollProfile,
)
from paydar.store.vault import Vault
from paydar_contracts.folder import PaydarPaths

_FAST_KDF = KdfParams.TEST


def _new_unlocked_vault(tmp_path: Path) -> Vault:
    paths = PaydarPaths(tmp_path / "paydar_vault")
    vault, _ = Vault.init_new(paths, "planner-passphrase-123!", kdf=_FAST_KDF)
    vault.unlock("planner-passphrase-123!")
    return vault


def _seed_account_and_statement(  # noqa: PLR0913
    repos: Repos,
    *,
    account_id: str,
    display_label: str,
    account_class: str,
    account_type: str,
    statement_id: str,
    file_sha256: str,
    period_start: str,
    period_end: str,
    closing_balance_cents: int,
) -> tuple[str, str]:
    if repos.get_account(account_id) is None:
        repos.create_account(
            NewAccount(
                account_id=account_id,
                display_label=display_label,
                institution_key="chase",
                account_class=account_class,
                account_type=account_type,
            )
        )
    repos.upsert_ingestion_log(
        NewIngestionLog(
            file_sha256=file_sha256, source_name_hint=f"{file_sha256}.ofx", status="imported"
        )
    )
    repos.create_statement(
        NewStatement(
            statement_id=statement_id,
            account_id=account_id,
            file_sha256=file_sha256,
            period_start=period_start,
            period_end=period_end,
            opening_balance_cents=closing_balance_cents,
            closing_balance_cents=closing_balance_cents,
            balance_source="statement",
            recon_status="reconciled",
        )
    )
    return account_id, statement_id


# -- 1. Net Worth Tracker Tests --


def test_net_worth_computes_exact_assets_minus_liabilities_using_latest_statement(
    tmp_path: Path,
) -> None:
    vault = _new_unlocked_vault(tmp_path)
    with vault.write() as conn:
        repos = Repos(conn)
        # Older checking statement (should be superseded)
        _seed_account_and_statement(
            repos,
            account_id="acc_chk",
            display_label="Primary Checking",
            account_class="asset",
            account_type="checking",
            statement_id="stmt_chk_feb",
            file_sha256="sha_chk_feb",
            period_start="2026-02-01",
            period_end="2026-02-28",
            closing_balance_cents=400_000,
        )
        # Latest checking statement: $6,250.50
        _seed_account_and_statement(
            repos,
            account_id="acc_chk",
            display_label="Primary Checking",
            account_class="asset",
            account_type="checking",
            statement_id="stmt_chk_mar",
            file_sha256="sha_chk_mar",
            period_start="2026-03-01",
            period_end="2026-03-31",
            closing_balance_cents=625_050,
        )
        # Savings asset: $15,000.00
        _seed_account_and_statement(
            repos,
            account_id="acc_sav",
            display_label="High-Yield Savings",
            account_class="asset",
            account_type="savings",
            statement_id="stmt_sav_mar",
            file_sha256="sha_sav_mar",
            period_start="2026-03-01",
            period_end="2026-03-31",
            closing_balance_cents=1_500_000,
        )
        # Credit card liability: $3,250.25
        _seed_account_and_statement(
            repos,
            account_id="acc_cc",
            display_label="Sapphire Reserve",
            account_class="liability",
            account_type="credit_card",
            statement_id="stmt_cc_mar",
            file_sha256="sha_cc_mar",
            period_start="2026-03-01",
            period_end="2026-03-31",
            closing_balance_cents=325_025,
        )
        # Inactive account should be ignored
        _seed_account_and_statement(
            repos,
            account_id="acc_closed",
            display_label="Closed Card",
            account_class="liability",
            account_type="credit_card",
            statement_id="stmt_closed",
            file_sha256="sha_closed",
            period_start="2026-03-01",
            period_end="2026-03-31",
            closing_balance_cents=999_999,
        )
        repos.update_account("acc_closed", is_active=False)

    report = compute_net_worth(vault)
    assert report.as_of == "2026-03-31"
    assert report.total_assets_cents == 2_125_050
    assert report.total_liabilities_cents == 325_025
    assert report.net_worth_cents == 1_800_025
    assert len(report.accounts) == 3
    assert {a.account_id for a in report.accounts} == {"acc_chk", "acc_sav", "acc_cc"}


# -- 2. Subscriptions & Price-Hike Audit Tests --


def test_subscriptions_audit_catches_recurring_single_month_and_price_hike(
    tmp_path: Path,
) -> None:
    vault = _new_unlocked_vault(tmp_path)
    with vault.write() as conn:
        repos = Repos(conn)
        acct_id, stmt_id = _seed_account_and_statement(
            repos,
            account_id="acc_chk",
            display_label="Checking",
            account_class="asset",
            account_type="checking",
            statement_id="stmt_1",
            file_sha256="sha_1",
            period_start="2026-02-01",
            period_end="2026-03-31",
            closing_balance_cents=500_000,
        )
        repos.insert_transactions(
            [
                # Recurring internet bill (2 occurrences, stable $80.00)
                NewTransaction(
                    account_id=acct_id,
                    statement_id=stmt_id,
                    tx_date="2026-02-10",
                    post_date="2026-02-10",
                    raw_description="COMCAST INTERNET",
                    normalized_merchant="COMCAST",
                    amount_cents=-8_000,
                    dedupe_key="comcast-1",
                    direction="outflow",
                    category_id="internet_phone",
                    needs_review=False,
                ),
                NewTransaction(
                    account_id=acct_id,
                    statement_id=stmt_id,
                    tx_date="2026-03-12",
                    post_date="2026-03-12",
                    raw_description="COMCAST INTERNET",
                    normalized_merchant="COMCAST",
                    amount_cents=-8_000,
                    dedupe_key="comcast-2",
                    direction="outflow",
                    category_id="internet_phone",
                    needs_review=False,
                ),
                # Streaming subscription with +$5.00 price hike ($15.00 -> $20.00)
                NewTransaction(
                    account_id=acct_id,
                    statement_id=stmt_id,
                    tx_date="2026-02-15",
                    post_date="2026-02-15",
                    raw_description="NETFLIX.COM",
                    normalized_merchant="NETFLIX",
                    amount_cents=-1_500,
                    dedupe_key="netflix-1",
                    direction="outflow",
                    category_id="ent_streaming",
                    needs_review=False,
                ),
                NewTransaction(
                    account_id=acct_id,
                    statement_id=stmt_id,
                    tx_date="2026-03-17",
                    post_date="2026-03-17",
                    raw_description="NETFLIX.COM",
                    normalized_merchant="NETFLIX",
                    amount_cents=-2_000,
                    dedupe_key="netflix-2",
                    direction="outflow",
                    category_id="ent_streaming",
                    needs_review=False,
                ),
                # Single-month AI subscription (sub_ai_tools, only 1 occurrence)
                NewTransaction(
                    account_id=acct_id,
                    statement_id=stmt_id,
                    tx_date="2026-03-20",
                    post_date="2026-03-20",
                    raw_description="OPENAI CHATGPT PLUS",
                    normalized_merchant="OPENAI",
                    amount_cents=-2_000,
                    dedupe_key="openai-1",
                    direction="outflow",
                    category_id="sub_ai_tools",
                    needs_review=False,
                ),
            ]
        )

    audit = compute_subscriptions_audit(vault)
    by_merchant = {item.merchant: item for item in audit.items}

    assert set(by_merchant) == {"COMCAST", "NETFLIX", "OPENAI"}
    assert by_merchant["COMCAST"].monthly_equivalent_cents == 8_000
    assert by_merchant["COMCAST"].price_change_cents == 0
    assert by_merchant["NETFLIX"].last_amount_cents == 2_000
    assert by_merchant["NETFLIX"].price_change_cents == 500
    assert by_merchant["OPENAI"].occurrences == 1
    assert by_merchant["OPENAI"].category_id == "sub_ai_tools"
    assert by_merchant["OPENAI"].monthly_equivalent_cents == 2_000
    assert audit.price_hike_count == 1
    assert audit.total_monthly_cents == 12_000
    assert audit.total_annual_cents == 144_000


# -- 3. Debt Payoff Planner Tests --


def test_debt_avalanche_beats_snowball_when_high_apr_balance_is_larger() -> None:
    debts = [
        DebtInput(
            name="High-APR Credit Card",
            balance_cents=500_000,  # $5,000.00
            apr_bps=2499,  # 24.99% APR
            min_payment_cents=15_000,  # $150.00/mo
        ),
        DebtInput(
            name="Low-APR Auto Loan",
            balance_cents=150_000,  # $1,500.00
            apr_bps=600,  # 6.00% APR
            min_payment_cents=5_000,  # $50.00/mo
        ),
    ]
    plan = compare_debt_strategies(debts, extra_monthly_cents=20_000)

    assert plan.avalanche.strategy == "avalanche"
    assert plan.snowball.strategy == "snowball"
    assert plan.avalanche.payoff_order[0] == "High-APR Credit Card"
    assert plan.snowball.payoff_order[0] == "Low-APR Auto Loan"
    assert plan.avalanche.total_interest_cents < plan.snowball.total_interest_cents
    assert plan.interest_saved_by_avalanche_cents > 0
    assert plan.avalanche.months_to_payoff <= plan.snowball.months_to_payoff
    assert plan.months_saved_by_avalanche >= 0
    # Exact principal + interest == total paid for both strategies
    total_principal = sum(d.balance_cents for d in debts)
    assert plan.avalanche.total_paid_cents == total_principal + plan.avalanche.total_interest_cents
    assert plan.snowball.total_paid_cents == total_principal + plan.snowball.total_interest_cents


def test_debt_planner_caps_at_600_months_when_payment_too_low() -> None:
    debts = [
        DebtInput(
            name="Underpaid Card",
            balance_cents=1_000_000,
            apr_bps=3000,  # $250/mo interest
            min_payment_cents=1_000,  # $10/mo payment (< interest)
        )
    ]
    plan = compare_debt_strategies(debts, extra_monthly_cents=0)
    assert plan.avalanche.months_to_payoff == 600
    assert plan.snowball.months_to_payoff == 600


# -- 4. Category Budgets Service Tests --


def test_budgets_crud_and_ok_warning_exceeded_statuses(tmp_path: Path) -> None:
    vault = _new_unlocked_vault(tmp_path)
    with vault.write() as conn:
        repos = Repos(conn)
        acct_id, stmt_id = _seed_account_and_statement(
            repos,
            account_id="acc_chk",
            display_label="Checking",
            account_class="asset",
            account_type="checking",
            statement_id="stmt_b1",
            file_sha256="sha_b1",
            period_start="2026-03-01",
            period_end="2026-03-31",
            closing_balance_cents=300_000,
        )
        repos.insert_transactions(
            [
                # groceries: $200 spent vs $500 limit -> 40% (ok)
                NewTransaction(
                    account_id=acct_id,
                    statement_id=stmt_id,
                    tx_date="2026-03-10",
                    post_date="2026-03-10",
                    raw_description="TRADER JOES",
                    normalized_merchant="TRADER JOES",
                    amount_cents=-20_000,
                    dedupe_key="b-groceries",
                    direction="outflow",
                    category_id="groceries",
                    needs_review=False,
                ),
                # restaurants_dining: $170 spent vs $200 limit -> 85% (warning)
                NewTransaction(
                    account_id=acct_id,
                    statement_id=stmt_id,
                    tx_date="2026-03-12",
                    post_date="2026-03-12",
                    raw_description="LOCAL BISTRO",
                    normalized_merchant="LOCAL BISTRO",
                    amount_cents=-17_000,
                    dedupe_key="b-dining",
                    direction="outflow",
                    category_id="restaurants_dining",
                    needs_review=False,
                ),
                # ent_streaming: $60 spent vs $50 limit -> 120% (exceeded)
                NewTransaction(
                    account_id=acct_id,
                    statement_id=stmt_id,
                    tx_date="2026-03-15",
                    post_date="2026-03-15",
                    raw_description="STREAMING BUNDLE",
                    normalized_merchant="STREAMING BUNDLE",
                    amount_cents=-6_000,
                    dedupe_key="b-streaming",
                    direction="outflow",
                    category_id="ent_streaming",
                    needs_review=False,
                ),
            ]
        )

    upsert_budget(vault, "groceries", 40_000)
    # Upsert again to verify update semantics
    upsert_budget(vault, "groceries", 50_000)
    upsert_budget(vault, "restaurants_dining", 20_000)
    upsert_budget(vault, "ent_streaming", 5_000)

    with pytest.raises(ValueError, match="non-negative"):
        upsert_budget(vault, "groceries", -100)

    report = get_budgets_report(vault, period="30d")
    by_cat = {str(row["category_id"]): row for row in report}

    assert by_cat["groceries"]["limit_cents"] == 50_000
    assert by_cat["groceries"]["spent_cents"] == 20_000
    assert by_cat["groceries"]["remaining_cents"] == 30_000
    assert by_cat["groceries"]["pct_used"] == 40
    assert by_cat["groceries"]["status"] == "ok"

    assert by_cat["restaurants_dining"]["spent_cents"] == 17_000
    assert by_cat["restaurants_dining"]["remaining_cents"] == 3_000
    assert by_cat["restaurants_dining"]["pct_used"] == 85
    assert by_cat["restaurants_dining"]["status"] == "warning"

    assert by_cat["ent_streaming"]["spent_cents"] == 6_000
    assert by_cat["ent_streaming"]["remaining_cents"] == -1_000
    assert by_cat["ent_streaming"]["pct_used"] == 120
    assert by_cat["ent_streaming"]["status"] == "exceeded"


# -- 5. Grounded Local "Ask Paydar" Q&A Tests --


def test_answer_local_question_grounds_every_intent_in_exact_vault_numbers(
    tmp_path: Path,
) -> None:
    vault = _new_unlocked_vault(tmp_path)
    with vault.write() as conn:
        repos = Repos(conn)
        chk_id, chk_stmt = _seed_account_and_statement(
            repos,
            account_id="acc_chk",
            display_label="Checking",
            account_class="asset",
            account_type="checking",
            statement_id="stmt_qa_chk",
            file_sha256="sha_qa_chk",
            period_start="2026-03-01",
            period_end="2026-03-31",
            closing_balance_cents=800_000,  # $8,000.00
        )
        _seed_account_and_statement(
            repos,
            account_id="acc_cc",
            display_label="Credit Card",
            account_class="liability",
            account_type="credit_card",
            statement_id="stmt_qa_cc",
            file_sha256="sha_qa_cc",
            period_start="2026-03-01",
            period_end="2026-03-31",
            closing_balance_cents=150_000,  # $1,500.00
        )
        repos.insert_transactions(
            [
                # Income: $5,000.00
                NewTransaction(
                    account_id=chk_id,
                    statement_id=chk_stmt,
                    tx_date="2026-03-01",
                    post_date="2026-03-01",
                    raw_description="ACME PAYROLL",
                    normalized_merchant="ACME PAYROLL",
                    amount_cents=500_000,
                    dedupe_key="qa-pay",
                    direction="inflow",
                    category_id="income_paycheck",
                    needs_review=False,
                ),
                # Needs (rent): $2,000.00
                NewTransaction(
                    account_id=chk_id,
                    statement_id=chk_stmt,
                    tx_date="2026-03-02",
                    post_date="2026-03-02",
                    raw_description="APARTMENT RENT",
                    normalized_merchant="APARTMENT RENT",
                    amount_cents=-200_000,
                    dedupe_key="qa-rent",
                    direction="outflow",
                    category_id="housing_rent",
                    needs_review=False,
                ),
                # AI Subscription: $20.00
                NewTransaction(
                    account_id=chk_id,
                    statement_id=chk_stmt,
                    tx_date="2026-03-10",
                    post_date="2026-03-10",
                    raw_description="ANTHROPIC CLAUDE PRO",
                    normalized_merchant="ANTHROPIC",
                    amount_cents=-2_000,
                    dedupe_key="qa-ai",
                    direction="outflow",
                    category_id="sub_ai_tools",
                    needs_review=False,
                ),
                # Fees/Interest: $35.00
                NewTransaction(
                    account_id=chk_id,
                    statement_id=chk_stmt,
                    tx_date="2026-03-15",
                    post_date="2026-03-15",
                    raw_description="LATE FEE",
                    normalized_merchant="BANK FEE",
                    amount_cents=-3_500,
                    dedupe_key="qa-fee",
                    direction="outflow",
                    category_id="fees_interest",
                    needs_review=False,
                ),
            ]
        )

    sts = answer_local_question(vault, "What is my safe to spend right now?")
    assert sts.offline is True
    assert "$8,000.00" in sts.answer
    assert "safe_to_spend_cents=800000" in sts.facts_used

    nw = answer_local_question(vault, "What is my net worth?")
    assert "$6,500.00" in nw.answer
    assert "$8,000.00" in nw.answer
    assert "$1,500.00" in nw.answer

    inc = answer_local_question(vault, "How much income did I make?")
    assert "$5,000.00" in inc.answer

    spend = answer_local_question(vault, "What are my top spending categories?")
    assert "$2,055.00" in spend.answer
    assert "$2,000.00" in spend.answer

    subs = answer_local_question(vault, "Show me my AI tools and subscriptions")
    assert "ANTHROPIC" in subs.answer
    assert "$20.00" in subs.answer

    ef = answer_local_question(vault, "How long is my emergency fund runway?")
    assert "$8,000.00" in ef.answer
    assert "4 month(s)" in ef.answer

    sav = answer_local_question(vault, "What is my 50/30/20 savings rate?")
    assert "$5,000.00" in sav.answer
    assert "savings_pct=" in " ".join(sav.facts_used)

    fees = answer_local_question(vault, "How much did I pay in fees and interest?")
    assert "$35.00" in fees.answer
    assert "fees_interest_cents=3500" in fees.facts_used


# -- 6. Manual Assets, Liabilities & Pre-Tax Payroll Tests --


def test_migration_0002_applies_on_init_new_and_unlock(tmp_path: Path) -> None:
    paths = PaydarPaths(tmp_path / "mig_vault")
    vault, _ = Vault.init_new(paths, "mig-passphrase-123!", kdf=_FAST_KDF)
    report = vault.unlock("mig-passphrase-123!")
    assert report.integrity_ok is True
    assert report.migrations_applied == []

    with vault.read() as conn:
        versions = {
            int(r[0]) for r in conn.execute("SELECT version FROM schema_migrations").fetchall()
        }
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
    assert 1 in versions
    assert 2 in versions
    assert "manual_balances" in tables
    assert "payroll_profile" in tables

    # Simulate an older v1 vault by dropping v2 tables and schema_migrations entry, then re-unlocking
    with vault.write() as conn:
        conn.execute("DROP TABLE manual_balances")
        conn.execute("DROP TABLE payroll_profile")
        conn.execute("DELETE FROM schema_migrations WHERE version = 2")
    vault.lock()

    reopened = Vault.open(paths)
    unlock_report = reopened.unlock("mig-passphrase-123!")
    assert unlock_report.migrations_applied == [2]
    with reopened.read() as conn:
        assert Repos(conn).list_manual_balances() == []
        assert Repos(conn).get_payroll_profile() is None


def test_manual_balances_update_net_worth_and_preload_debt_inputs(tmp_path: Path) -> None:
    vault = _new_unlocked_vault(tmp_path)
    with vault.write() as conn:
        repos = Repos(conn)
        _seed_account_and_statement(
            repos,
            account_id="acc_chk",
            display_label="Checking",
            account_class="asset",
            account_type="checking",
            statement_id="stmt_chk_1",
            file_sha256="sha_chk_1",
            period_start="2026-03-01",
            period_end="2026-03-31",
            closing_balance_cents=500_000,  # $5,000.00
        )
        k401 = repos.upsert_manual_balance(
            NewManualBalance(
                label="Vanguard 401(k)",
                item_class="asset",
                item_type="retirement_401k",
                balance_cents=8_500_000,  # $85,000.00
            )
        )
        auto_loan = repos.upsert_manual_balance(
            NewManualBalance(
                label="Auto Loan",
                item_class="liability",
                item_type="auto_loan",
                balance_cents=1_800_000,  # $18,000.00
                apr_bps=599,  # 5.99% APR
                min_payment_cents=35_000,  # $350.00/mo
            )
        )
        # Paid-off zero-balance liability should not preload into debt inputs
        repos.upsert_manual_balance(
            NewManualBalance(
                label="Paid-Off Loan",
                item_class="liability",
                item_type="personal_loan",
                balance_cents=0,
                apr_bps=999,
                min_payment_cents=10_000,
            )
        )

    nw = compute_net_worth(vault)
    assert nw.total_assets_cents == 9_000_000  # $5,000 + $85,000
    assert nw.total_liabilities_cents == 1_800_000  # $18,000
    assert nw.net_worth_cents == 7_200_000  # $72,000.00
    by_id = {a.account_id: a for a in nw.accounts}
    assert by_id[k401.item_id].display_label == "Vanguard 401(k)"
    assert by_id[k401.item_id].as_of == k401.updated_at[:10]
    assert by_id[auto_loan.item_id].balance_cents == 1_800_000

    debts = list_debt_inputs_from_vault(vault)
    assert debts == [
        DebtInput(
            name="Auto Loan",
            balance_cents=1_800_000,
            apr_bps=599,
            min_payment_cents=35_000,
        )
    ]

    # Verify upsert update and delete
    with vault.write() as conn:
        repos = Repos(conn)
        updated = repos.upsert_manual_balance(
            NewManualBalance(
                label="Auto Loan",
                item_class="liability",
                item_type="auto_loan",
                balance_cents=1_750_000,
                apr_bps=599,
                min_payment_cents=35_000,
            ),
            item_id=auto_loan.item_id,
        )
        assert updated.balance_cents == 1_750_000
        assert repos.delete_manual_balance(k401.item_id) is True
        assert repos.delete_manual_balance("missing_id") is False

    nw_after = compute_net_worth(vault)
    assert nw_after.total_assets_cents == 500_000
    assert nw_after.total_liabilities_cents == 1_750_000
    assert nw_after.net_worth_cents == -1_250_000


def test_payroll_profile_computes_exact_pretax_and_true_savings_rate(tmp_path: Path) -> None:
    vault = _new_unlocked_vault(tmp_path)
    with vault.write() as conn:
        repos = Repos(conn)
        chk_id, chk_stmt = _seed_account_and_statement(
            repos,
            account_id="acc_chk",
            display_label="Checking",
            account_class="asset",
            account_type="checking",
            statement_id="stmt_pr_chk",
            file_sha256="sha_pr_chk",
            period_start="2026-03-01",
            period_end="2026-03-31",
            closing_balance_cents=1_200_000,
        )
        repos.insert_transactions(
            [
                # Net paycheck deposits: $6,500.00
                NewTransaction(
                    account_id=chk_id,
                    statement_id=chk_stmt,
                    tx_date="2026-03-05",
                    post_date="2026-03-05",
                    raw_description="ACME PAYROLL",
                    normalized_merchant="ACME PAYROLL",
                    amount_cents=650_000,
                    dedupe_key="pr-pay",
                    direction="inflow",
                    category_id="income_paycheck",
                    needs_review=False,
                ),
                # Total spend: $4,500.00 -> post-tax savings = $2,000.00 (200_000 cents)
                NewTransaction(
                    account_id=chk_id,
                    statement_id=chk_stmt,
                    tx_date="2026-03-06",
                    post_date="2026-03-06",
                    raw_description="RENT",
                    normalized_merchant="RENT",
                    amount_cents=-450_000,
                    dedupe_key="pr-rent",
                    direction="outflow",
                    category_id="housing_rent",
                    needs_review=False,
                ),
            ]
        )

    # Without payroll profile: defaults are 0 and None
    baseline = compute_financial_health(vault)
    assert baseline.pretax_savings_monthly_cents == 0
    assert baseline.true_savings_rate_pct is None

    # Save payroll profile: $5,000 biweekly gross, $750 401k, $150 HSA
    with vault.write() as conn:
        saved = Repos(conn).upsert_payroll_profile(
            UpsertPayrollProfile(
                gross_pay_cents=500_000,
                pre_tax_401k_cents=75_000,
                pre_tax_hsa_cents=15_000,
                pre_tax_other_cents=10_000,
                taxes_withheld_cents=110_000,
                cadence="biweekly",
            )
        )
    assert saved.profile_id == 1
    assert monthly_pretax_savings_cents(saved) == 195_000  # (90_000 * 26) // 12
    assert monthly_gross_cents(saved) == 1_083_333  # (500_000 * 26) // 12

    health = compute_financial_health(vault)
    assert health.pretax_savings_monthly_cents == 195_000
    # ((max(0, 650_000 - 450_000) + 195_000) * 100) // 1_083_333 == 39_500_000 // 1_083_333 == 36
    assert health.true_savings_rate_pct == 36

    # Verify all cadences use exact integer math
    def _profile(cadence: str) -> PayrollProfileRow:
        return PayrollProfileRow(
            profile_id=1,
            gross_pay_cents=100_000,
            pre_tax_401k_cents=10_000,
            pre_tax_hsa_cents=2_000,
            pre_tax_other_cents=0,
            taxes_withheld_cents=0,
            cadence=cadence,
            updated_at="2026-03-31T00:00:00Z",
        )

    assert monthly_pretax_savings_cents(_profile("monthly")) == 12_000
    assert monthly_gross_cents(_profile("monthly")) == 100_000
    assert monthly_pretax_savings_cents(_profile("semimonthly")) == 24_000
    assert monthly_gross_cents(_profile("semimonthly")) == 200_000
    assert monthly_pretax_savings_cents(_profile("weekly")) == 52_000
    assert monthly_gross_cents(_profile("weekly")) == 433_333
