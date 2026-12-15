"""Wave 1.6 recurring calendar + 30/90-day cash-flow forecast (pure, explicit as_of)."""

from __future__ import annotations

from datetime import date

from paydar.insights.forecast import (
    build_calendar,
    build_forecast,
    detect_recurring_series,
    project_dates,
)
from paydar.store.repos import AccountRow, PayrollProfileRow, StatementRow, TransactionRow

_CHK = "acc_chk"


def _account(account_id: str = _CHK, *, account_type: str = "checking") -> AccountRow:
    return AccountRow(
        account_id=account_id,
        display_label="Checking",
        institution_key="chase",
        account_class="asset",
        account_type=account_type,
        last4="1234",
        owner_label=None,
        include_in_sts=True,
        is_active=True,
        created_at="2026-01-01T00:00:00Z",
    )


def _statement(closing_cents: int, *, period_end: str = "2026-11-14") -> StatementRow:
    return StatementRow(
        statement_id="stmt_1",
        account_id=_CHK,
        file_sha256="sha",
        period_start="2026-10-15",
        period_end=period_end,
        opening_balance_cents=0,
        closing_balance_cents=closing_cents,
        balance_source="statement",
        recon_status="reconciled",
        recon_expected_cents=closing_cents,
        recon_computed_cents=closing_cents,
        recon_delta_cents=0,
        created_at="2026-11-15T00:00:00Z",
    )


def _tx(  # noqa: PLR0913
    tx_id: str,
    on: str,
    merchant: str,
    amount_cents: int,
    *,
    direction: str = "outflow",
    category_id: str = "housing_rent",
    transfer_status: str = "n_a",
    account_id: str = _CHK,
) -> TransactionRow:
    return TransactionRow(
        tx_id=tx_id,
        account_id=account_id,
        statement_id="stmt_1",
        status="posted",
        tx_date=on,
        post_date=on,
        raw_description=merchant,
        normalized_merchant=merchant,
        amount_cents=amount_cents,
        fitid=None,
        dedupe_key=tx_id,
        occurrence_index=0,
        category_id=category_id,
        direction=direction,
        transfer_status=transfer_status,
        matched_tx_id=None,
        categorization_source="rule",
        needs_review=False,
        review_reason=None,
        is_reimbursable=False,
        note=None,
    )


def _rent() -> list[TransactionRow]:
    return [
        _tx("r1", "2026-09-01", "landlord", -150_000),
        _tx("r2", "2026-10-01", "landlord", -150_000),
        _tx("r3", "2026-11-01", "landlord", -150_000),
    ]


def _semimonthly_pay() -> list[TransactionRow]:
    return [
        _tx(f"p{i}", on, "acme payroll", 200_000, direction="inflow", category_id="income_paycheck")
        for i, on in enumerate(("2026-10-15", "2026-10-31", "2026-11-15", "2026-11-30"))
    ]


def test_monthly_bill_projects_next_due() -> None:
    (series,) = detect_recurring_series(_rent(), as_of=date(2026, 11, 15))
    assert series.kind == "bill"
    assert series.cadence == "monthly"
    assert series.amount_cents == 150_000
    assert series.next_date == date(2026, 12, 1)
    assert project_dates(series, date(2026, 11, 16), date(2027, 2, 1)) == [
        date(2026, 12, 1),
        date(2027, 1, 1),
        date(2027, 2, 1),
    ]


def test_weekly_and_annual_cadences_detected() -> None:
    txs = [
        _tx("w1", "2026-10-30", "gym", -1_000, category_id="fitness_wellness"),
        _tx("w2", "2026-11-06", "gym", -1_000, category_id="fitness_wellness"),
        _tx("w3", "2026-11-13", "gym", -1_000, category_id="fitness_wellness"),
        _tx("a1", "2024-03-10", "insurer", -90_000, category_id="insurance"),
        _tx("a2", "2025-03-10", "insurer", -90_000, category_id="insurance"),
    ]
    by_cadence = {s.cadence: s for s in detect_recurring_series(txs, as_of=date(2026, 11, 15))}
    assert by_cadence["weekly"].next_date == date(2026, 11, 20)
    assert by_cadence["annual"].next_date == date(2027, 3, 10)


def test_semimonthly_payday_projection() -> None:
    forecast = build_forecast(
        accounts=[_account()],
        statements=[_statement(0, period_end="2026-11-30")],
        transactions=_semimonthly_pay(),
        payroll=None,
        as_of=date(2026, 12, 1),
        days=30,
    )
    paydays = [e for e in forecast.events if e.kind == "payday"]
    assert [e.date for e in paydays] == [date(2026, 12, 15), date(2026, 12, 31)]
    assert all(e.amount_cents == 200_000 for e in paydays)


def test_payroll_profile_sets_payday_amount_and_cadence() -> None:
    profile = PayrollProfileRow(
        profile_id=1,
        gross_pay_cents=300_000,
        pre_tax_401k_cents=30_000,
        pre_tax_hsa_cents=10_000,
        pre_tax_other_cents=0,
        taxes_withheld_cents=60_000,
        cadence="semimonthly",
        updated_at="2026-11-01T00:00:00Z",
    )
    forecast = build_forecast(
        accounts=[_account()],
        statements=[_statement(0, period_end="2026-11-30")],
        transactions=_semimonthly_pay(),
        payroll=profile,
        as_of=date(2026, 12, 1),
        days=30,
    )
    paydays = [e for e in forecast.events if e.kind == "payday"]
    assert [e.amount_cents for e in paydays] == [200_000, 200_000]
    assert forecast.daily[-1].balance_cents == 400_000


def test_forecast_flags_first_negative_day() -> None:
    forecast = build_forecast(
        accounts=[_account()],
        statements=[_statement(100_000)],
        transactions=_rent(),
        payroll=None,
        as_of=date(2026, 11, 15),
        days=30,
    )
    assert len(forecast.daily) == 30
    assert forecast.start_balance_cents == 100_000
    assert forecast.first_below_threshold == date(2026, 12, 1)
    by_day = {d.date: d.balance_cents for d in forecast.daily}
    assert by_day[date(2026, 11, 30)] == 100_000
    assert by_day[date(2026, 12, 1)] == -50_000
    assert forecast.min_balance_cents == -50_000


def test_forecast_says_when_its_starting_balance_is_old() -> None:
    fresh = build_forecast(
        accounts=[_account()],
        statements=[_statement(100_000)],
        transactions=(),
        payroll=None,
        as_of=date(2026, 11, 15),
        days=30,
    )
    old = build_forecast(
        accounts=[_account()],
        statements=[_statement(100_000, period_end="2026-06-30")],
        transactions=(),
        payroll=None,
        as_of=date(2026, 11, 15),
        days=30,
    )
    assert fresh.start_balance_notes == ()
    assert old.start_balance_notes == ("Checking: statement data is stale",)


def test_forecast_threshold_above_zero() -> None:
    forecast = build_forecast(
        accounts=[_account()],
        statements=[_statement(200_000)],
        transactions=_rent(),
        payroll=None,
        as_of=date(2026, 11, 15),
        days=30,
        threshold_cents=60_000,
    )
    assert forecast.first_below_threshold == date(2026, 12, 1)


def test_forecast_excludes_internal_transfers() -> None:
    txs = [
        _tx("t1", "2026-09-05", "to savings", -100_000, category_id="internal_transfer"),
        _tx("t2", "2026-10-05", "to savings", -100_000, category_id="internal_transfer"),
        _tx("t3", "2026-11-05", "to savings", -100_000, category_id="internal_transfer"),
        _tx("m1", "2026-09-07", "cc autopay", -40_000, transfer_status="matched"),
        _tx("m2", "2026-10-07", "cc autopay", -40_000, transfer_status="matched"),
        _tx("m3", "2026-11-07", "cc autopay", -40_000, transfer_status="matched"),
    ]
    assert detect_recurring_series(txs, as_of=date(2026, 11, 15)) == ()
    forecast = build_forecast(
        accounts=[_account()],
        statements=[_statement(100_000)],
        transactions=txs,
        payroll=None,
        as_of=date(2026, 11, 15),
        days=90,
    )
    assert forecast.events == ()
    assert forecast.first_below_threshold is None
    assert {d.balance_cents for d in forecast.daily} == {100_000}


def test_forecast_ignores_non_liquid_accounts() -> None:
    card = AccountRow(
        account_id="acc_cc",
        display_label="Card",
        institution_key="chase",
        account_class="liability",
        account_type="credit_card",
        last4="9999",
        owner_label=None,
        include_in_sts=False,
        is_active=True,
        created_at="2026-01-01T00:00:00Z",
    )
    txs = [
        _tx(f"c{i}", on, "streamer", -1_599, category_id="ent_streaming", account_id="acc_cc")
        for i, on in enumerate(("2026-09-03", "2026-10-03", "2026-11-03"))
    ]
    forecast = build_forecast(
        accounts=[_account(), card],
        statements=[_statement(100_000)],
        transactions=txs,
        payroll=None,
        as_of=date(2026, 11, 15),
        days=30,
    )
    assert forecast.events == ()


def test_calendar_lists_bills_and_paydays_by_date() -> None:
    cal = build_calendar(
        accounts=[_account()],
        transactions=[*_rent(), *_semimonthly_pay()],
        payroll=None,
        as_of=date(2026, 12, 1),
        month="2027-01",
    )
    assert [(e.date, e.kind) for e in cal] == [
        (date(2027, 1, 1), "bill"),
        (date(2027, 1, 15), "payday"),
        (date(2027, 1, 31), "payday"),
    ]
