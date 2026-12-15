"""In-app alert generation, dedupe and read-time message rendering.

Stored alert rows carry only kind, severity, a reference id and a dedupe key
(``kind:ref:period``). Merchant names and person names are never persisted; the
message text is rendered at read time from the referenced row.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta

from paydar.advisor.budgets import compute_budget_month
from paydar.advisor.planner import compute_subscriptions_audit
from paydar.insights.forecast import compute_forecast, is_internal_transfer
from paydar.insights.goals import list_goal_progress
from paydar.insights.safe_to_spend import _latest_statement_by_account
from paydar.store.people import excluded_account_ids
from paydar.store.repos import AlertRuleRow, NewAlert, Repos, TransactionRow
from paydar.store.vault import Vault

GENERATED_KINDS = (
    "budget_exceeded",
    "statement_due",
    "low_balance",
    "large_tx",
    "price_hike",
    "goal_off_track",
)
ALERT_RULE_KINDS = (*GENERATED_KINDS, "holder_unknown")
DEFAULT_THRESHOLDS: Mapping[str, int] = {"large_tx": 50_000, "low_balance": 0}
STATEMENT_DUE_DAYS = 35
LARGE_TX_LOOKBACK_DAYS = 35
LOW_BALANCE_HORIZON_DAYS = 30
_CENTS_PER_DOLLAR = 100
_LIQUID_REF = "liquid"


@dataclass(frozen=True, slots=True)
class AlertView:
    """An unread alert with its message rendered at read time."""

    alert_id: str
    kind: str
    severity: str
    ref_id: str | None
    created_at: str
    message: str


def dedupe_key(kind: str, ref: str, period: str) -> str:
    """``kind:ref:period``; the period is a ``YYYY-MM`` month."""
    return f"{kind}:{ref}:{period}"


def effective_rule(repos: Repos, kind: str) -> AlertRuleRow:
    """Stored rule for ``kind`` or the default (enabled, default threshold)."""
    stored = repos.get_alert_rule(kind)
    default_threshold = DEFAULT_THRESHOLDS.get(kind)
    if stored is None:
        return AlertRuleRow(kind=kind, enabled=True, threshold_cents=default_threshold)
    if stored.threshold_cents is None and default_threshold is not None:
        return AlertRuleRow(kind=kind, enabled=stored.enabled, threshold_cents=default_threshold)
    return stored


def _alert(kind: str, severity: str, ref: str | None, period: str) -> NewAlert:
    return NewAlert(
        kind=kind,
        severity=severity,
        ref_id=ref,
        dedupe_key=dedupe_key(kind, ref or _LIQUID_REF, period),
    )


def _merchant_key(tx: TransactionRow) -> str:
    return tx.normalized_merchant.strip().upper()


def _latest_outflow_by_merchant(transactions: list[TransactionRow]) -> dict[str, TransactionRow]:
    latest: dict[str, TransactionRow] = {}
    for tx in transactions:
        if tx.status != "posted" or tx.direction != "outflow" or not _merchant_key(tx):
            continue
        prev = latest.get(_merchant_key(tx))
        if prev is None or (tx.post_date, tx.tx_id) > (prev.post_date, prev.tx_id):
            latest[_merchant_key(tx)] = tx
    return latest


def generate_alert_candidates(vault: Vault, *, today: date) -> list[NewAlert]:  # noqa: PLR0912
    """Evaluate every enabled alert kind against vault data as of ``today``."""
    period = f"{today.year:04d}-{today.month:02d}"
    with vault.read() as conn:
        repos = Repos(conn)
        rules = {kind: effective_rule(repos, kind) for kind in GENERATED_KINDS}
        excluded = excluded_account_ids(repos)
        accounts = [
            a for a in repos.list_accounts(active_only=True) if a.account_id not in excluded
        ]
        statements = [s for s in repos.list_statements() if s.account_id not in excluded]
        transactions = [t for t in repos.list_transactions() if t.account_id not in excluded]
        transfer_ids = frozenset(
            c.category_id
            for c in repos.list_categories(active_only=False)
            if c.group_key == "transfer"
        ) | {"internal_transfer"}
    enabled = {kind for kind, rule in rules.items() if rule.enabled}
    out: list[NewAlert] = []

    if "budget_exceeded" in enabled:
        # Same numbers as the Budgets tab: assigned + rollover carry - spent (splits included).
        for line in compute_budget_month(vault, period).categories:
            if line.assigned_cents > 0 and line.available_cents < 0:
                out.append(_alert("budget_exceeded", "warn", line.category_id, period))

    if "statement_due" in enabled:
        latest = _latest_statement_by_account(statements, with_balance=False)
        for acct in accounts:
            stmt = latest.get(acct.account_id)
            ended = date.fromisoformat(stmt.period_end) if stmt is not None else None
            if ended is None or (today - ended).days > STATEMENT_DUE_DAYS:
                out.append(_alert("statement_due", "info", acct.account_id, period))

    if "low_balance" in enabled:
        forecast = compute_forecast(vault, today=today, days=LOW_BALANCE_HORIZON_DAYS)
        if forecast.first_below_threshold is not None:
            severity = "critical" if forecast.min_balance_cents < 0 else "warn"
            out.append(_alert("low_balance", severity, None, period))

    if "large_tx" in enabled:
        threshold = rules["large_tx"].threshold_cents or DEFAULT_THRESHOLDS["large_tx"]
        since = today - timedelta(days=LARGE_TX_LOOKBACK_DAYS)
        for tx in transactions:
            posted = date.fromisoformat(tx.post_date)
            if (
                tx.status == "posted"
                and tx.direction == "outflow"
                and since <= posted <= today
                and abs(tx.amount_cents) >= threshold
                and not is_internal_transfer(tx, transfer_ids)
            ):
                out.append(_alert("large_tx", "info", tx.tx_id, tx.post_date[:7]))

    if "price_hike" in enabled:
        latest_tx = _latest_outflow_by_merchant(transactions)
        for item in compute_subscriptions_audit(vault).items:
            hike_tx = latest_tx.get(item.merchant)
            if item.price_change_cents > 0 and hike_tx is not None:
                out.append(_alert("price_hike", "info", hike_tx.tx_id, period))

    if "goal_off_track" in enabled:
        for progress in list_goal_progress(vault, today=today):
            if not progress.on_track:
                out.append(_alert("goal_off_track", "warn", progress.goal_id, period))

    return out


def refresh_alerts(vault: Vault, today: date) -> int:
    """Generate alerts and insert the ones not already raised; returns the number inserted."""
    candidates = generate_alert_candidates(vault, today=today)
    inserted = 0
    with vault.write() as conn:
        repos = Repos(conn)
        for candidate in candidates:
            if repos.insert_alert_if_new(candidate) is not None:
                inserted += 1
    return inserted


def _usd(cents: int) -> str:
    dollars, rem = divmod(abs(cents), _CENTS_PER_DOLLAR)
    return f"${dollars:,}.{rem:02d}"


def _message(repos: Repos, kind: str, ref_id: str | None) -> str:  # noqa: PLR0911
    if kind == "budget_exceeded" and ref_id:
        category = repos.get_category(ref_id)
        return f"Budget exceeded: {category.name if category else ref_id}."
    if kind == "statement_due":
        acct = repos.get_account(ref_id) if ref_id else None
        ending = f" ending {acct.last4}" if acct is not None and acct.last4 else ""
        return f"No statement in the last {STATEMENT_DUE_DAYS} days for the account{ending}."
    if kind == "low_balance":
        return (
            "Projected liquid balance falls below your low-balance threshold "
            f"within {LOW_BALANCE_HORIZON_DAYS} days."
        )
    tx = repos.get_transaction(ref_id) if ref_id else None
    if kind == "large_tx":
        detail = f" of {_usd(tx.amount_cents)} on {tx.post_date}" if tx is not None else ""
        return f"Large transaction{detail}."
    if kind == "price_hike":
        detail = f" (now {_usd(tx.amount_cents)})" if tx is not None else ""
        return f"A recurring charge went up in price{detail}."
    if kind == "goal_off_track" and ref_id:
        goal = repos.get_goal(ref_id)
        return f"Goal '{goal.name}' is off track." if goal else "A goal is off track."
    if kind == "holder_unknown":
        return "A statement has an account holder that needs review."
    return f"Alert: {kind}."


def list_alert_views(vault: Vault) -> list[AlertView]:
    """Unread, undismissed alerts with messages built from their reference ids."""
    with vault.read() as conn:
        repos = Repos(conn)
        return [
            AlertView(
                alert_id=a.alert_id,
                kind=a.kind,
                severity=a.severity,
                ref_id=a.ref_id,
                created_at=a.created_at,
                message=_message(repos, a.kind, a.ref_id),
            )
            for a in repos.list_unread_alerts()
        ]
