"""Wave 1.7 in-app alerts: one generation test per kind, dedupe, and no raw merchant/names."""

from __future__ import annotations

from datetime import date
from typing import Any

from paydar.insights.alerts import list_alert_views, refresh_alerts
from paydar.store.repos import AlertRow, NewPerson, Repos
from paydar.store.vault import Vault

TODAY = date(2026, 12, 12)


def _unread(vault: Vault) -> list[AlertRow]:
    with vault.read() as conn:
        return Repos(conn).list_unread_alerts()


def _refs(vault: Vault, kind: str) -> list[str | None]:
    return sorted((a.ref_id for a in _unread(vault) if a.kind == kind), key=str)


def test_budget_exceeded_alert(vault: Vault, seed: Any) -> None:
    acct = seed.account()
    stmt = seed.statement(
        acct, period_start="2026-12-01", period_end="2026-12-10", closing_cents=9_000_000
    )
    seed.tx(acct, stmt, on="2026-12-05", merchant="COSTCO", amount_cents=-15_000)
    seed.tx(
        acct,
        stmt,
        on="2026-12-06",
        merchant="DINER",
        amount_cents=-1_000,
        category_id="restaurants_dining",
    )
    with vault.write() as conn:
        repos = Repos(conn)
        repos.upsert_budget("groceries", 10_000)
        repos.upsert_budget("restaurants_dining", 10_000)

    refresh_alerts(vault, TODAY)

    assert _refs(vault, "budget_exceeded") == ["groceries"]


def test_statement_due_alert(vault: Vault, seed: Any) -> None:
    stale = seed.account(last4="1111")
    fresh = seed.account(last4="2222")
    seed.statement(
        stale, period_start="2026-09-01", period_end="2026-10-01", closing_cents=1_000_000
    )
    seed.statement(
        fresh, period_start="2026-11-01", period_end="2026-12-01", closing_cents=1_000_000
    )

    refresh_alerts(vault, TODAY)

    assert _refs(vault, "statement_due") == [stale]


def test_low_balance_alert(vault: Vault, seed: Any) -> None:
    acct = seed.account()
    stmt = seed.statement(
        acct, period_start="2026-09-01", period_end="2026-12-01", closing_cents=100_000
    )
    for on in ("2026-09-20", "2026-10-20", "2026-11-20"):
        seed.tx(
            acct,
            stmt,
            on=on,
            merchant="LANDLORD",
            amount_cents=-150_000,
            category_id="housing_rent",
        )

    refresh_alerts(vault, TODAY)

    alerts = [a for a in _unread(vault) if a.kind == "low_balance"]
    assert len(alerts) == 1
    assert alerts[0].severity == "critical"


def test_large_tx_alert(vault: Vault, seed: Any) -> None:
    acct = seed.account()
    stmt = seed.statement(
        acct, period_start="2026-12-01", period_end="2026-12-10", closing_cents=9_000_000
    )
    big = seed.tx(acct, stmt, on="2026-12-03", merchant="BIG TV STORE", amount_cents=-60_000)
    medium = seed.tx(acct, stmt, on="2026-12-04", merchant="SHOES", amount_cents=-40_000)
    seed.tx(
        acct,
        stmt,
        on="2026-12-04",
        merchant="SAVINGS",
        amount_cents=-90_000,
        category_id="internal_transfer",
    )

    refresh_alerts(vault, TODAY)
    assert _refs(vault, "large_tx") == [big]

    with vault.write() as conn:
        Repos(conn).set_alert_rule("large_tx", enabled=True, threshold_cents=30_000)
    refresh_alerts(vault, TODAY)
    assert _refs(vault, "large_tx") == sorted([big, medium])


def test_price_hike_alert(vault: Vault, seed: Any) -> None:
    acct = seed.account()
    stmt = seed.statement(
        acct, period_start="2026-09-01", period_end="2026-12-01", closing_cents=9_000_000
    )
    seed.tx(
        acct,
        stmt,
        on="2026-09-10",
        merchant="NETFLIX",
        amount_cents=-1_549,
        category_id="ent_streaming",
    )
    seed.tx(
        acct,
        stmt,
        on="2026-10-10",
        merchant="NETFLIX",
        amount_cents=-1_549,
        category_id="ent_streaming",
    )
    latest = seed.tx(
        acct,
        stmt,
        on="2026-11-10",
        merchant="NETFLIX",
        amount_cents=-1_799,
        category_id="ent_streaming",
    )

    refresh_alerts(vault, TODAY)

    assert _refs(vault, "price_hike") == [latest]


def test_disabled_rule_suppresses_kind(vault: Vault, seed: Any) -> None:
    acct = seed.account()
    seed.statement(
        acct, period_start="2026-09-01", period_end="2026-10-01", closing_cents=1_000_000
    )
    with vault.write() as conn:
        Repos(conn).set_alert_rule("statement_due", enabled=False)

    refresh_alerts(vault, TODAY)

    assert _refs(vault, "statement_due") == []


def test_alert_dedupe_same_month(vault: Vault, seed: Any) -> None:
    acct = seed.account()
    seed.statement(
        acct, period_start="2026-09-01", period_end="2026-10-01", closing_cents=1_000_000
    )

    first = refresh_alerts(vault, TODAY)
    second = refresh_alerts(vault, TODAY)
    later_same_month = refresh_alerts(vault, date(2026, 12, 28))

    assert first == 1
    assert second == 0
    assert later_same_month == 0
    with vault.read() as conn:
        rows = conn.execute("SELECT dedupe_key FROM alerts").fetchall()
    assert [str(r[0]) for r in rows] == [f"statement_due:{acct}:2026-12"]
    assert refresh_alerts(vault, date(2027, 1, 2)) == 1


def test_alert_payload_has_no_raw_merchant_or_names(vault: Vault, seed: Any) -> None:
    with vault.write() as conn:
        Repos(conn).create_person(NewPerson(display_name="Alice Wonderland", relationship="spouse"))
    acct = seed.account(label="Checking")
    stmt = seed.statement(
        acct, period_start="2026-09-01", period_end="2026-10-01", closing_cents=10_000
    )
    seed.tx(
        acct,
        stmt,
        on="2026-09-10",
        merchant="NETFLIX",
        amount_cents=-1_549,
        category_id="ent_streaming",
    )
    seed.tx(
        acct,
        stmt,
        on="2026-10-10",
        merchant="NETFLIX",
        amount_cents=-1_799,
        category_id="ent_streaming",
    )
    seed.tx(acct, stmt, on="2026-12-02", merchant="BIG TV STORE", amount_cents=-80_000)

    refresh_alerts(vault, TODAY)

    with vault.read() as conn:
        stored = [tuple(str(v) for v in r) for r in conn.execute("SELECT * FROM alerts").fetchall()]
    views = list_alert_views(vault)
    kinds = {v.kind for v in views}
    assert {"large_tx", "price_hike", "statement_due"} <= kinds
    blob = repr(stored) + repr(views)
    for needle in ("NETFLIX", "BIG TV", "ALICE", "WONDERLAND"):
        assert needle not in blob.upper()
    assert all(v.message for v in views)


def _exclude(vault: Vault, account_id: str) -> None:
    with vault.write() as conn:
        repos = Repos(conn)
        other = repos.create_person(
            NewPerson(display_name="Sample Parent", relationship="parent", include_in_totals=False)
        )
        repos.link_account_holder(account_id, other.person_id, role="primary")


def test_excluded_person_account_raises_no_alerts(vault: Vault, seed: Any) -> None:
    from paydar.insights.forecast import compute_forecast  # noqa: PLC0415

    acct = seed.account(last4="9999")
    stmt = seed.statement(
        acct, period_start="2026-09-01", period_end="2026-10-01", closing_cents=100_000
    )
    for on in ("2026-09-20", "2026-10-20", "2026-11-20"):
        seed.tx(
            acct,
            stmt,
            on=on,
            merchant="LANDLORD",
            amount_cents=-150_000,
            category_id="housing_rent",
        )
    seed.tx(acct, stmt, on="2026-12-03", merchant="BIG TV STORE", amount_cents=-60_000)
    _exclude(vault, acct)

    refresh_alerts(vault, TODAY)

    kinds = {a.kind for a in _unread(vault)}
    assert not kinds & {"large_tx", "statement_due", "low_balance"}
    assert compute_forecast(vault, today=TODAY, days=30).start_balance_cents == 0
