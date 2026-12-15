"""Tests for the Safe-to-Spend, recurring bill, payday, and budget progress engine."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from paydar.crypto.envelope import KdfParams
from paydar.insights.safe_to_spend import (
    BudgetProgress,
    CashFlowBreakdown,
    compute_budget_progress,
    compute_dashboard_insights,
    compute_safe_to_spend,
    detect_recurring_bills,
    estimate_next_payday,
)
from paydar.store.repos import (
    AccountRow,
    NewAccount,
    NewIngestionLog,
    NewStatement,
    NewTransaction,
    Repos,
    StatementRow,
    TransactionRow,
)
from paydar.store.vault import Vault
from paydar_contracts.folder import PaydarPaths


def _make_account(  # noqa: PLR0913
    account_id: str,
    *,
    display_label: str = "Checking",
    account_class: str = "asset",
    account_type: str = "checking",
    include_in_sts: bool = True,
    is_active: bool = True,
) -> AccountRow:
    return AccountRow(
        account_id=account_id,
        display_label=display_label,
        institution_key="chase",
        account_class=account_class,
        account_type=account_type,
        last4="1234",
        owner_label=None,
        include_in_sts=include_in_sts,
        is_active=is_active,
        created_at="2026-01-01T00:00:00Z",
    )


def _make_statement(  # noqa: PLR0913
    statement_id: str,
    account_id: str,
    *,
    period_start: str,
    period_end: str,
    closing_balance_cents: int | None,
    recon_status: str = "reconciled",
    created_at: str = "2026-03-01T00:00:00Z",
) -> StatementRow:
    return StatementRow(
        statement_id=statement_id,
        account_id=account_id,
        file_sha256=f"sha_{statement_id}",
        period_start=period_start,
        period_end=period_end,
        opening_balance_cents=0,
        closing_balance_cents=closing_balance_cents,
        balance_source="statement",
        recon_status=recon_status,
        recon_expected_cents=closing_balance_cents,
        recon_computed_cents=closing_balance_cents,
        recon_delta_cents=0,
        created_at=created_at,
    )


def _make_tx(  # noqa: PLR0913
    tx_id: str,
    *,
    account_id: str = "acc_chk",
    post_date: str,
    merchant: str,
    amount_cents: int,
    direction: str = "outflow",
    category_id: str = "housing_rent",
) -> TransactionRow:
    return TransactionRow(
        tx_id=tx_id,
        account_id=account_id,
        statement_id="stmt_1",
        status="posted",
        tx_date=post_date,
        post_date=post_date,
        raw_description=merchant,
        normalized_merchant=merchant,
        amount_cents=amount_cents,
        fitid=None,
        dedupe_key=f"dedupe_{tx_id}",
        occurrence_index=0,
        category_id=category_id,
        direction=direction,
        transfer_status="n_a",
        matched_tx_id=None,
        categorization_source="rule",
        needs_review=False,
        review_reason=None,
        is_reimbursable=False,
        note=None,
    )


def test_safe_to_spend_worked_example() -> None:
    """Exact integer-cent worked example with checking + savings, bills, payday, and allowance."""
    as_of = date(2026, 3, 20)
    accounts = [
        _make_account("acc_chk", display_label="Main Checking", account_type="checking"),
        _make_account("acc_sav", display_label="High-Yield Savings", account_type="savings"),
        # Excluded from STS (include_in_sts=False)
        _make_account(
            "acc_tax",
            display_label="Tax Reserve",
            account_type="savings",
            include_in_sts=False,
        ),
        # Liability account (never included in liquid balance)
        _make_account(
            "acc_cc",
            display_label="Sapphire Card",
            account_class="liability",
            account_type="credit_card",
            include_in_sts=True,
        ),
    ]
    statements = [
        # Older checking statement (should be ignored in favor of newer)
        _make_statement(
            "s_chk_old",
            "acc_chk",
            period_start="2026-01-01",
            period_end="2026-01-31",
            closing_balance_cents=100_000,
            created_at="2026-02-01T00:00:00Z",
        ),
        # Latest checking: $3,200.00
        _make_statement(
            "s_chk_new",
            "acc_chk",
            period_start="2026-02-15",
            period_end="2026-03-15",
            closing_balance_cents=320_000,
            created_at="2026-03-16T00:00:00Z",
        ),
        # Latest savings: $1,800.00 -> total liquid = $5,000.00 (500_000 cents)
        _make_statement(
            "s_sav_new",
            "acc_sav",
            period_start="2026-02-15",
            period_end="2026-03-15",
            closing_balance_cents=180_000,
            created_at="2026-03-16T00:00:00Z",
        ),
        _make_statement(
            "s_tax",
            "acc_tax",
            period_start="2026-02-15",
            period_end="2026-03-15",
            closing_balance_cents=999_999,
        ),
        _make_statement(
            "s_cc",
            "acc_cc",
            period_start="2026-02-15",
            period_end="2026-03-15",
            closing_balance_cents=-120_000,
        ),
    ]
    transactions = [
        # Biweekly paychecks on Feb 27 and Mar 13 -> next payday Mar 27 (7 days after Mar 20)
        _make_tx(
            "p1",
            post_date="2026-02-27",
            merchant="ACME PAYROLL",
            amount_cents=250_000,
            direction="inflow",
            category_id="income_paycheck",
        ),
        _make_tx(
            "p2",
            post_date="2026-03-13",
            merchant="ACME PAYROLL",
            amount_cents=250_000,
            direction="inflow",
            category_id="income_paycheck",
        ),
        # Monthly Rent ($1,500.00) on Jan 25 and Feb 24 (30d cadence) -> next due Mar 26 (upcoming!)
        _make_tx(
            "r1",
            post_date="2026-01-25",
            merchant="OAKWOOD APTS",
            amount_cents=-150_000,
            category_id="housing_rent",
        ),
        _make_tx(
            "r2",
            post_date="2026-02-24",
            merchant="OAKWOOD APTS",
            amount_cents=-150_000,
            category_id="housing_rent",
        ),
        # Monthly Netflix ($15.99) on Jan 22 and Feb 21 (30d cadence) -> next due Mar 23 (upcoming!)
        _make_tx(
            "n1",
            post_date="2026-01-22",
            merchant="NETFLIX",
            amount_cents=-1_599,
            category_id="subscriptions",
        ),
        _make_tx(
            "n2",
            post_date="2026-02-21",
            merchant="NETFLIX",
            amount_cents=-1_599,
            category_id="subscriptions",
        ),
        # Monthly Electric ($85.00 / $90.00) on Feb 05 and Mar 07 (30d) -> next due Apr 06 (after payday)
        _make_tx(
            "u1",
            post_date="2026-02-05",
            merchant="CITY ELECTRIC",
            amount_cents=-8_500,
            category_id="utilities",
        ),
        _make_tx(
            "u2",
            post_date="2026-03-07",
            merchant="CITY ELECTRIC",
            amount_cents=-9_000,
            category_id="utilities",
        ),
    ]

    report = compute_safe_to_spend(
        accounts=accounts,
        statements=statements,
        transactions=transactions,
        as_of=as_of,
        savings_goal_cents=40_000,  # $400.00
        buffer_cents=50_000,  # $500.00
    )

    assert report.as_of_date == as_of
    assert report.liquid_balance_cents == 500_000
    assert report.next_payday == date(2026, 3, 27)
    assert report.days_until_payday == 7
    assert len(report.recurring_series) == 3
    assert [b.merchant for b in report.upcoming_bills] == ["NETFLIX", "OAKWOOD APTS"]
    assert report.upcoming_bills_cents == 151_599  # 150_000 + 1_599
    # 500_000 - 151_599 - 40_000 - 50_000 = 258_401 cents
    assert report.safe_to_spend_cents == 258_401
    # 258_401 // 7 = 36_914 cents/day
    assert report.daily_allowance_cents == 36_914
    assert report.is_provisional is False
    assert report.provisional_reasons == ()


def test_safe_to_spend_negative_yields_zero_daily_allowance() -> None:
    as_of = date(2026, 3, 20)
    accounts = [_make_account("acc_chk")]
    statements = [
        _make_statement(
            "s1",
            "acc_chk",
            period_start="2026-02-15",
            period_end="2026-03-15",
            closing_balance_cents=30_000,
        )
    ]

    report = compute_safe_to_spend(
        accounts=accounts,
        statements=statements,
        transactions=[],
        as_of=as_of,
        savings_goal_cents=0,
        buffer_cents=50_000,
    )

    assert report.safe_to_spend_cents == -20_000
    assert report.daily_allowance_cents == 0
    assert report.next_payday == date(2026, 4, 3)  # fallback 14 days
    assert report.days_until_payday == 14


def test_provisional_flag_on_statement_mismatch() -> None:
    as_of = date(2026, 3, 20)
    accounts = [_make_account("acc_chk", display_label="Everyday Checking")]
    statements = [
        _make_statement(
            "s_bad",
            "acc_chk",
            period_start="2026-02-15",
            period_end="2026-03-15",
            closing_balance_cents=200_000,
            recon_status="mismatch",
        )
    ]

    report = compute_safe_to_spend(
        accounts=accounts,
        statements=statements,
        transactions=[],
        as_of=as_of,
    )

    assert report.is_provisional is True
    assert len(report.provisional_reasons) == 1
    assert "mismatch" in report.provisional_reasons[0].lower()


def test_provisional_flag_on_stale_data() -> None:
    as_of = date(2026, 3, 20)
    accounts = [_make_account("acc_chk", display_label="Everyday Checking")]
    # 36 days old (2026-02-12 -> 2026-03-20 is 36 days > 35)
    statements = [
        _make_statement(
            "s_stale",
            "acc_chk",
            period_start="2026-01-13",
            period_end="2026-02-12",
            closing_balance_cents=200_000,
            recon_status="reconciled",
        )
    ]

    report = compute_safe_to_spend(
        accounts=accounts,
        statements=statements,
        transactions=[],
        as_of=as_of,
    )

    assert report.is_provisional is True
    assert len(report.provisional_reasons) == 1
    assert "stale" in report.provisional_reasons[0].lower()


def test_biweekly_paycheck_and_inflow_fallback_detection() -> None:
    as_of = date(2026, 3, 20)

    # 1. Explicit income_paycheck biweekly detection
    paychecks = [
        _make_tx(
            "p1",
            post_date="2026-02-13",
            merchant="EMPLOYER INC",
            amount_cents=310_000,
            direction="inflow",
            category_id="income_paycheck",
        ),
        _make_tx(
            "p2",
            post_date="2026-02-27",
            merchant="EMPLOYER INC",
            amount_cents=310_000,
            direction="inflow",
            category_id="income_paycheck",
        ),
        _make_tx(
            "p3",
            post_date="2026-03-13",
            merchant="EMPLOYER INC",
            amount_cents=310_000,
            direction="inflow",
            category_id="income_paycheck",
        ),
    ]
    est = estimate_next_payday(paychecks, as_of=as_of)
    assert est.source == "detected"
    assert est.cadence_days == 14
    assert est.expected_paycheck_cents == 310_000
    assert est.next_payday == date(2026, 3, 27)

    # 2. Uncategorized positive inflow >= $500 on checking account
    uncat_inflows = [
        _make_tx(
            "i1",
            account_id="acc_chk",
            post_date="2026-02-01",
            merchant="DIRECT DEP CO",
            amount_cents=200_000,
            direction="inflow",
            category_id="uncategorized",
        ),
        _make_tx(
            "i2",
            account_id="acc_chk",
            post_date="2026-03-01",
            merchant="DIRECT DEP CO",
            amount_cents=200_000,
            direction="inflow",
            category_id="uncategorized",
        ),
    ]
    est_inflow = estimate_next_payday(
        uncat_inflows,
        as_of=as_of,
        checking_account_ids={"acc_chk"},
    )
    assert est_inflow.source == "detected"
    assert est_inflow.cadence_days == 28
    assert est_inflow.expected_paycheck_cents == 200_000
    assert est_inflow.next_payday == date(2026, 3, 29)

    # 3. Fallback when no recurring paychecks exist
    fallback = estimate_next_payday([], as_of=as_of, fallback_days=14)
    assert fallback.source == "fallback"
    assert fallback.next_payday == date(2026, 4, 3)
    assert fallback.cadence_days == 14
    assert fallback.expected_paycheck_cents == 0


def test_detect_recurring_bills_filters_irregular_amounts_and_cadence() -> None:
    as_of = date(2026, 3, 20)
    txs = [
        # Valid monthly rent
        _make_tx("r1", post_date="2026-01-01", merchant="LANDLORD", amount_cents=-180_000),
        _make_tx("r2", post_date="2026-02-01", merchant="LANDLORD", amount_cents=-180_000),
        _make_tx("r3", post_date="2026-03-01", merchant="LANDLORD", amount_cents=-180_000),
        # Valid biweekly gym
        _make_tx(
            "g1",
            post_date="2026-02-20",
            merchant="GYM CLUB",
            amount_cents=-2_500,
            category_id="fitness",
        ),
        _make_tx(
            "g2",
            post_date="2026-03-06",
            merchant="GYM CLUB",
            amount_cents=-2_500,
            category_id="fitness",
        ),
        # Rejected: >15% amount variance
        _make_tx("v1", post_date="2026-01-10", merchant="AMAZON", amount_cents=-5_000),
        _make_tx("v2", post_date="2026-02-10", merchant="AMAZON", amount_cents=-12_000),
        # Rejected: non-recurring cadence (5 days apart)
        _make_tx("c1", post_date="2026-03-01", merchant="COFFEE SHOP", amount_cents=-600),
        _make_tx("c2", post_date="2026-03-06", merchant="COFFEE SHOP", amount_cents=-600),
    ]

    items = detect_recurring_bills(txs, as_of=as_of)
    by_merchant = {item.merchant: item for item in items}

    assert set(by_merchant) == {"GYM CLUB", "LANDLORD"}
    assert by_merchant["LANDLORD"].cadence_days == 29  # median of [31, 28] = 29
    assert by_merchant["LANDLORD"].expected_cents == 180_000
    assert by_merchant["LANDLORD"].next_due_date == date(2026, 3, 30)
    assert by_merchant["LANDLORD"].occurrences == 3

    assert by_merchant["GYM CLUB"].cadence_days == 14
    assert by_merchant["GYM CLUB"].expected_cents == 2_500
    assert by_merchant["GYM CLUB"].next_due_date == date(2026, 3, 20) + (
        date(2026, 4, 3) - date(2026, 3, 20)
    )


def test_compute_budget_progress_statuses() -> None:
    budgets = [
        ("groceries", 50_000),  # 50% -> ok
        ("dining", 20_000),  # 80% -> warning
        ("shopping", 10_000),  # 125% -> exceeded
        ("travel", 30_000),  # 0% -> ok
    ]
    spend = {
        "groceries": 25_000,
        "dining": 16_000,
        "shopping": 12_500,
    }

    progress = compute_budget_progress(budgets=budgets, spend_by_category=spend)

    assert progress == (
        BudgetProgress(
            category_id="groceries",
            limit_cents=50_000,
            spent_cents=25_000,
            remaining_cents=25_000,
            pct_used=50,
            status="ok",
        ),
        BudgetProgress(
            category_id="dining",
            limit_cents=20_000,
            spent_cents=16_000,
            remaining_cents=4_000,
            pct_used=80,
            status="warning",
        ),
        BudgetProgress(
            category_id="shopping",
            limit_cents=10_000,
            spent_cents=12_500,
            remaining_cents=-2_500,
            pct_used=125,
            status="exceeded",
        ),
        BudgetProgress(
            category_id="travel",
            limit_cents=30_000,
            spent_cents=0,
            remaining_cents=30_000,
            pct_used=0,
            status="ok",
        ),
    )


def test_dashboard_cashflow_breakdown_identities_and_files_count(tmp_path: Path) -> None:
    """CashFlowBreakdown satisfies all 3 exact accounting identities and counts distinct files."""
    paths = PaydarPaths(tmp_path / "breakdown_vault")
    vault, _ = Vault.init_new(paths, "breakdown-pass-123!", kdf=KdfParams.TEST)
    vault.unlock("breakdown-pass-123!")

    try:
        with vault.write() as conn:
            repos = Repos(conn)
            chk = repos.create_account(
                NewAccount(
                    display_label="Checking",
                    institution_key="chase",
                    account_class="asset",
                    account_type="checking",
                    last4="1111",
                    include_in_sts=True,
                )
            )
            sav = repos.create_account(
                NewAccount(
                    display_label="Savings",
                    institution_key="chase",
                    account_class="asset",
                    account_type="savings",
                    last4="2222",
                    include_in_sts=True,
                )
            )
            cc = repos.create_account(
                NewAccount(
                    display_label="Sapphire",
                    institution_key="chase",
                    account_class="liability",
                    account_type="credit_card",
                    last4="3333",
                    include_in_sts=False,
                )
            )

            # Two statements share one multi-account PDF file_sha256; third is a separate file.
            repos.upsert_ingestion_log(
                NewIngestionLog(
                    file_sha256="sha_multi_acct_pdf_1",
                    source_name_hint="chase_july.pdf",
                    status="imported",
                )
            )
            repos.upsert_ingestion_log(
                NewIngestionLog(
                    file_sha256="sha_card_pdf_2",
                    source_name_hint="sapphire_july.pdf",
                    status="imported",
                )
            )
            s_chk = repos.create_statement(
                NewStatement(
                    account_id=chk.account_id,
                    file_sha256="sha_multi_acct_pdf_1",
                    period_start="2026-07-01",
                    period_end="2026-07-31",
                    opening_balance_cents=100_000,
                    closing_balance_cents=300_000,
                    balance_source="statement",
                    recon_status="reconciled",
                )
            )
            repos.create_statement(
                NewStatement(
                    account_id=sav.account_id,
                    file_sha256="sha_multi_acct_pdf_1",
                    period_start="2026-07-01",
                    period_end="2026-07-31",
                    opening_balance_cents=50_000,
                    closing_balance_cents=50_000,
                    balance_source="statement",
                    recon_status="reconciled",
                )
            )
            s_cc = repos.create_statement(
                NewStatement(
                    account_id=cc.account_id,
                    file_sha256="sha_card_pdf_2",
                    period_start="2026-07-01",
                    period_end="2026-07-31",
                    opening_balance_cents=0,
                    closing_balance_cents=40_000,
                    balance_source="statement",
                    recon_status="reconciled",
                )
            )

            # Salary paycheck: +$4,000.00
            repos.insert_transaction(
                NewTransaction(
                    account_id=chk.account_id,
                    statement_id=s_chk.statement_id,
                    tx_date="2026-07-15",
                    post_date="2026-07-15",
                    raw_description="ACME PAYROLL",
                    normalized_merchant="ACME PAYROLL",
                    amount_cents=400_000,
                    dedupe_key="k1",
                    direction="inflow",
                    category_id="income_paycheck",
                    categorization_source="rule",
                    needs_review=False,
                )
            )
            # Other income (interest/uncategorized deposit): +$25.50
            repos.insert_transaction(
                NewTransaction(
                    account_id=chk.account_id,
                    statement_id=s_chk.statement_id,
                    tx_date="2026-07-20",
                    post_date="2026-07-20",
                    raw_description="INTEREST PAYMENT",
                    normalized_merchant="INTEREST PAYMENT",
                    amount_cents=2_550,
                    dedupe_key="k2",
                    direction="inflow",
                    category_id="uncategorized",
                    categorization_source="rule",
                    needs_review=False,
                )
            )
            # Rent expense on checking: -$1,500.00
            repos.insert_transaction(
                NewTransaction(
                    account_id=chk.account_id,
                    statement_id=s_chk.statement_id,
                    tx_date="2026-07-05",
                    post_date="2026-07-05",
                    raw_description="OAKWOOD RENT",
                    normalized_merchant="OAKWOOD RENT",
                    amount_cents=-150_000,
                    dedupe_key="k3",
                    direction="outflow",
                    category_id="housing_rent",
                    categorization_source="rule",
                    needs_review=False,
                )
            )
            # Credit card purchase (liability positive = outflow): $400.00
            repos.insert_transaction(
                NewTransaction(
                    account_id=cc.account_id,
                    statement_id=s_cc.statement_id,
                    tx_date="2026-07-10",
                    post_date="2026-07-10",
                    raw_description="WHOLE FOODS",
                    normalized_merchant="WHOLE FOODS",
                    amount_cents=40_000,
                    dedupe_key="k4",
                    direction="outflow",
                    category_id="groceries",
                    categorization_source="rule",
                    needs_review=False,
                )
            )
            # P2P Zelle outflow: -$300.00, P2P Venmo reimbursement inflow: +$120.00 -> net P2P = +$180.00
            repos.insert_transaction(
                NewTransaction(
                    account_id=chk.account_id,
                    statement_id=s_chk.statement_id,
                    tx_date="2026-07-12",
                    post_date="2026-07-12",
                    raw_description="ZELLE TO ALEX",
                    normalized_merchant="ZELLE",
                    amount_cents=-30_000,
                    dedupe_key="k5",
                    direction="outflow",
                    category_id="p2p_zelle",
                    categorization_source="rule",
                    needs_review=False,
                )
            )
            repos.insert_transaction(
                NewTransaction(
                    account_id=chk.account_id,
                    statement_id=s_chk.statement_id,
                    tx_date="2026-07-14",
                    post_date="2026-07-14",
                    raw_description="VENMO FROM SAM",
                    normalized_merchant="VENMO",
                    amount_cents=12_000,
                    dedupe_key="k6",
                    direction="inflow",
                    category_id="p2p_venmo",
                    categorization_source="rule",
                    needs_review=False,
                )
            )
            # Internal transfer / CC payment legs: -$400 checking, -$400 CC -> $800 excluded volume
            repos.insert_transaction(
                NewTransaction(
                    account_id=chk.account_id,
                    statement_id=s_chk.statement_id,
                    tx_date="2026-07-25",
                    post_date="2026-07-25",
                    raw_description="CHASE CARD AUTOPAY",
                    normalized_merchant="CHASE CARD AUTOPAY",
                    amount_cents=-40_000,
                    dedupe_key="k7",
                    direction="transfer",
                    category_id="internal_transfer",
                    transfer_status="matched",
                    categorization_source="rule",
                    needs_review=False,
                )
            )
            repos.insert_transaction(
                NewTransaction(
                    account_id=cc.account_id,
                    statement_id=s_cc.statement_id,
                    tx_date="2026-07-25",
                    post_date="2026-07-25",
                    raw_description="PAYMENT THANK YOU",
                    normalized_merchant="PAYMENT THANK YOU",
                    amount_cents=-40_000,
                    dedupe_key="k8",
                    direction="transfer",
                    category_id="internal_transfer",
                    transfer_status="matched",
                    categorization_source="rule",
                    needs_review=False,
                )
            )

        report = compute_dashboard_insights(vault, period="all")
        bd = report.breakdown
        assert bd == CashFlowBreakdown(
            salary_cents=400_000,
            other_income_cents=2_550,
            expenses_cents=190_000,
            p2p_net_cents=18_000,
            net_cash_flow_cents=194_550,
            transfers_excluded_cents=80_000,
            files_count=2,
        )
        # Exact accounting identities
        assert bd.salary_cents + bd.other_income_cents == report.income_cents
        assert bd.expenses_cents + bd.p2p_net_cents == report.net_spend_cents
        assert bd.net_cash_flow_cents == report.income_cents - report.net_spend_cents
    finally:
        vault.lock()


def test_balance_comes_from_latest_statement_that_has_one() -> None:
    """A newer file without a balance (CSV with no balance column) must not hide the account."""
    from paydar.insights.safe_to_spend import _latest_statement_by_account  # noqa: PLC0415
    from paydar.store.repos import StatementRow  # noqa: PLC0415

    def stmt(sid: str, end: str, closing: int | None) -> StatementRow:
        return StatementRow(
            statement_id=sid,
            account_id="a1",
            file_sha256=sid,
            period_start="2026-07-01",
            period_end=end,
            opening_balance_cents=None,
            closing_balance_cents=closing,
            balance_source="statement" if closing is not None else "none",
            recon_status="pending",
            recon_expected_cents=None,
            recon_computed_cents=None,
            recon_delta_cents=None,
            created_at="2026-12-14T00:00:00Z",
        )

    latest = _latest_statement_by_account(
        [stmt("pdf", "2026-07-31", 95_000), stmt("csv", "2026-08-05", None)]
    )
    assert latest["a1"].statement_id == "pdf"
