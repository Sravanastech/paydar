"""Wave 1.5 goals: progress sources, on-track math, STS subtraction, debt-plan payoff date."""

from __future__ import annotations

from datetime import date
from typing import Any

from paydar.advisor.planner import DebtInput, compare_debt_strategies
from paydar.insights.alerts import refresh_alerts
from paydar.insights.goals import add_months, list_goal_progress, whole_months_between
from paydar.insights.safe_to_spend import compute_dashboard_insights
from paydar.store.repos import NewGoal, NewManualBalance, Repos
from paydar.store.vault import Vault

TODAY = date(2026, 12, 12)


def _create_goal(vault: Vault, goal: NewGoal) -> str:
    with vault.write() as conn:
        return Repos(conn).create_goal(goal).goal_id


def test_whole_months_between_is_integer_calendar_math() -> None:
    assert whole_months_between(date(2026, 12, 12), date(2027, 12, 12)) == 12
    assert whole_months_between(date(2026, 12, 12), date(2027, 12, 11)) == 11
    assert whole_months_between(date(2026, 12, 12), date(2026, 1, 1)) == 0
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)


def test_goal_progress_from_linked_account(vault: Vault, seed: Any) -> None:
    acct = seed.account(label="HYSA", account_type="savings")
    seed.statement(acct, period_start="2026-11-01", period_end="2026-11-30", closing_cents=300_000)
    goal_id = _create_goal(
        vault,
        NewGoal(
            name="Emergency fund",
            kind="savings",
            target_cents=1_000_000,
            target_date="2027-12-12",
            linked_account_id=acct,
            monthly_contribution_cents=100_000,
        ),
    )

    (progress,) = list_goal_progress(vault, today=TODAY)

    assert progress.goal_id == goal_id
    assert progress.current_cents == 300_000
    assert progress.source == "account"
    assert progress.months_left == 12
    assert progress.projected_cents == 1_500_000
    assert progress.on_track is True
    assert progress.pct_complete == 30


def test_goal_progress_from_manual_item_then_contributions(vault: Vault) -> None:
    with vault.write() as conn:
        repos = Repos(conn)
        item = repos.upsert_manual_balance(
            NewManualBalance(
                label="Brokerage", item_class="asset", item_type="brokerage", balance_cents=50_000
            )
        )
        manual_goal = repos.create_goal(
            NewGoal(
                name="Invest",
                kind="savings",
                target_cents=100_000,
                linked_manual_item_id=item.item_id,
            )
        )
        contrib_goal = repos.create_goal(
            NewGoal(
                name="Trip",
                kind="sinking_fund",
                target_cents=200_000,
                target_date="2027-03-12",
                monthly_contribution_cents=10_000,
            )
        )
        repos.upsert_goal_contribution(contrib_goal.goal_id, "2026-10", 20_000)
        repos.upsert_goal_contribution(contrib_goal.goal_id, "2026-11", 30_000)

    by_id = {p.goal_id: p for p in list_goal_progress(vault, today=TODAY)}
    assert by_id[manual_goal.goal_id].current_cents == 50_000
    assert by_id[manual_goal.goal_id].source == "manual"
    trip = by_id[contrib_goal.goal_id]
    assert trip.current_cents == 50_000
    assert trip.source == "contributions"
    assert trip.projected_cents == 80_000
    assert trip.on_track is False


def test_goal_off_track_raises_alert(vault: Vault) -> None:
    goal_id = _create_goal(
        vault,
        NewGoal(
            name="House",
            kind="savings",
            target_cents=1_000_000,
            target_date="2027-06-12",
            monthly_contribution_cents=10_000,
        ),
    )
    _create_goal(
        vault,
        NewGoal(name="Easy", kind="savings", target_cents=1_000, monthly_contribution_cents=1_000),
    )

    refresh_alerts(vault, TODAY)

    with vault.read() as conn:
        alerts = Repos(conn).list_unread_alerts()
    goal_alerts = [a for a in alerts if a.kind == "goal_off_track"]
    assert [a.ref_id for a in goal_alerts] == [goal_id]


def test_sts_subtracts_goal_contributions(vault: Vault, seed: Any) -> None:
    acct = seed.account()
    seed.statement(acct, period_start="2026-11-01", period_end="2026-11-30", closing_cents=500_000)
    before = compute_dashboard_insights(vault, today=TODAY).safe_to_spend_cents

    _create_goal(
        vault,
        NewGoal(name="A", kind="savings", target_cents=10_000, monthly_contribution_cents=20_000),
    )
    _create_goal(
        vault,
        NewGoal(
            name="B", kind="sinking_fund", target_cents=10_000, monthly_contribution_cents=30_000
        ),
    )
    archived = _create_goal(
        vault,
        NewGoal(name="C", kind="savings", target_cents=10_000, monthly_contribution_cents=99_999),
    )
    with vault.write() as conn:
        Repos(conn).archive_goal(archived)

    after = compute_dashboard_insights(vault, today=TODAY).safe_to_spend_cents
    assert before == 500_000
    assert after == 500_000 - 50_000


def test_debt_payoff_goal_uses_debt_plan_schedule(vault: Vault) -> None:
    with vault.write() as conn:
        repos = Repos(conn)
        card = repos.upsert_manual_balance(
            NewManualBalance(
                label="Card",
                item_class="liability",
                item_type="credit_card",
                balance_cents=120_000,
                apr_bps=2_400,
                min_payment_cents=10_000,
            )
        )
        goal = repos.create_goal(
            NewGoal(
                name="Kill the card",
                kind="debt_payoff",
                target_cents=150_000,
                target_date="2027-12-12",
                linked_manual_item_id=card.item_id,
                monthly_contribution_cents=10_000,
            )
        )

    plan = compare_debt_strategies(
        [DebtInput(name="Card", balance_cents=120_000, apr_bps=2_400, min_payment_cents=10_000)],
        extra_monthly_cents=10_000,
    )
    (progress,) = list_goal_progress(vault, today=TODAY)

    assert progress.goal_id == goal.goal_id
    assert progress.current_cents == 30_000  # paid down from the 150_000 target
    assert progress.payoff_date == add_months(TODAY, plan.avalanche.months_to_payoff).isoformat()
    assert progress.on_track is True


def test_goal_progress_ignores_excluded_person_account(vault: Vault, seed: Any) -> None:
    from paydar.store.repos import NewPerson, Repos  # noqa: PLC0415

    acct = seed.account(label="HYSA", account_type="savings")
    seed.statement(acct, period_start="2026-11-01", period_end="2026-11-30", closing_cents=300_000)
    _create_goal(
        vault,
        NewGoal(name="Fund", kind="savings", target_cents=1_000_000, linked_account_id=acct),
    )
    with vault.write() as conn:
        repos = Repos(conn)
        other = repos.create_person(
            NewPerson(display_name="Sample Parent", relationship="parent", include_in_totals=False)
        )
        repos.link_account_holder(acct, other.person_id, role="primary")

    (progress,) = list_goal_progress(vault, today=TODAY)
    assert progress.current_cents == 0
