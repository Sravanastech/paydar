"""Planning routes: goals, cash-flow forecast, recurring calendar, alerts and alert rules."""

from __future__ import annotations

import dataclasses
import sqlite3
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from paydar.crypto.lockstate import VaultLocked
from paydar.insights.alerts import ALERT_RULE_KINDS, effective_rule, list_alert_views
from paydar.insights.forecast import FORECAST_HORIZONS, compute_calendar, compute_forecast
from paydar.insights.goals import GoalProgress, list_goal_progress
from paydar.store.repos import NewGoal, Repos
from paydar.store.vault import Vault

_MONTH_PATTERN = r"^\d{4}-(0[1-9]|1[0-2])$"
_DATE_PATTERN = r"^\d{4}-\d{2}-\d{2}$"
_MAX_CENTS = 10**13
_MIN_YEAR = 1900


class _StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GoalBody(_StrictBody):
    name: str = Field(min_length=1, max_length=120)
    kind: Literal["savings", "sinking_fund", "debt_payoff"]
    target_cents: int = Field(gt=0, le=_MAX_CENTS)
    target_date: str | None = Field(default=None, pattern=_DATE_PATTERN)
    linked_account_id: str | None = None
    linked_manual_item_id: str | None = None
    monthly_contribution_cents: int = Field(ge=0, le=_MAX_CENTS, default=0)


class ContributionBody(_StrictBody):
    month: str = Field(pattern=_MONTH_PATTERN)
    amount_cents: int = Field(ge=-_MAX_CENTS, le=_MAX_CENTS)


class AlertRuleBody(_StrictBody):
    enabled: bool = True
    threshold_cents: int | None = Field(default=None, ge=0)


def _today() -> date:
    """Request-boundary date; all planning logic below takes ``today`` explicitly."""
    return datetime.now(UTC).date()


def _new_goal(body: GoalBody) -> NewGoal:
    if body.target_date is not None:
        try:
            date.fromisoformat(body.target_date)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid target_date") from exc
    return NewGoal(
        name=body.name,
        kind=body.kind,
        target_cents=body.target_cents,
        target_date=body.target_date,
        linked_account_id=body.linked_account_id,
        linked_manual_item_id=body.linked_manual_item_id,
        monthly_contribution_cents=body.monthly_contribution_cents,
    )


def build_planning_router(require_unlocked: Callable[[], Vault]) -> APIRouter:  # noqa: PLR0915
    """Routes mounted under the shared ``/api/v1`` router."""
    router = APIRouter()

    def _progress(vault: Vault, goal_id: str) -> dict[str, Any]:
        found: tuple[GoalProgress, ...] = list_goal_progress(vault, today=_today(), goal_id=goal_id)
        if not found:
            raise HTTPException(status_code=404, detail="Goal not found")
        return dataclasses.asdict(found[0])

    def _write_goal(vault: Vault, body: GoalBody, goal_id: str | None) -> str:
        goal = _new_goal(body)
        try:
            with vault.write() as conn:
                repos = Repos(conn)
                if goal_id is None:
                    saved_id: str | None = repos.create_goal(goal).goal_id
                else:
                    updated = repos.update_goal(goal_id, goal)
                    saved_id = updated.goal_id if updated is not None else None
                if saved_id is not None:
                    vault.append_audit(
                        conn, "goal_saved", subject_id=saved_id, payload={"kind": body.kind}
                    )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=400, detail="Unknown linked account or item") from exc
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc
        if saved_id is None:
            raise HTTPException(status_code=404, detail="Goal not found")
        return saved_id

    @router.get("/goals")
    def get_goals(include_archived: bool = False) -> dict[str, Any]:
        vault = require_unlocked()
        items = list_goal_progress(vault, today=_today(), include_archived=include_archived)
        return {"items": [dataclasses.asdict(p) for p in items]}

    @router.post("/goals")
    def post_goal(body: GoalBody) -> dict[str, Any]:
        vault = require_unlocked()
        return _progress(vault, _write_goal(vault, body, None))

    @router.get("/goals/{goal_id}")
    def get_goal(goal_id: str) -> dict[str, Any]:
        return _progress(require_unlocked(), goal_id)

    @router.put("/goals/{goal_id}")
    def put_goal(goal_id: str, body: GoalBody) -> dict[str, Any]:
        vault = require_unlocked()
        return _progress(vault, _write_goal(vault, body, goal_id))

    @router.post("/goals/{goal_id}/archive")
    def post_goal_archive(goal_id: str) -> dict[str, Any]:
        vault = require_unlocked()
        with vault.write() as conn:
            archived = Repos(conn).archive_goal(goal_id)
            if archived:
                vault.append_audit(conn, "goal_archived", subject_id=goal_id)
        if not archived:
            raise HTTPException(status_code=404, detail="Goal not found or already archived")
        return {"ok": True, "goal_id": goal_id}

    @router.get("/goals/{goal_id}/contributions")
    def get_goal_contributions(goal_id: str) -> dict[str, Any]:
        vault = require_unlocked()
        with vault.read() as conn:
            repos = Repos(conn)
            if repos.get_goal(goal_id) is None:
                raise HTTPException(status_code=404, detail="Goal not found")
            rows = repos.list_goal_contributions(goal_id)
        return {"items": [dataclasses.asdict(r) for r in rows]}

    @router.post("/goals/{goal_id}/contributions")
    def post_goal_contribution(goal_id: str, body: ContributionBody) -> dict[str, Any]:
        vault = require_unlocked()
        with vault.write() as conn:
            repos = Repos(conn)
            if repos.get_goal(goal_id) is None:
                raise HTTPException(status_code=404, detail="Goal not found")
            repos.upsert_goal_contribution(goal_id, body.month, body.amount_cents)
            vault.append_audit(
                conn,
                "goal_contribution_saved",
                subject_id=goal_id,
                payload={"month": body.month, "amount_cents": body.amount_cents},
            )
        return _progress(vault, goal_id)

    @router.get("/forecast")
    def get_forecast(days: int = 30) -> dict[str, Any]:
        vault = require_unlocked()
        if days not in FORECAST_HORIZONS:
            raise HTTPException(status_code=422, detail="days must be 30 or 90")
        forecast = compute_forecast(vault, today=_today(), days=days)
        return dataclasses.asdict(forecast)

    @router.get("/calendar")
    def get_calendar(month: str = Query(pattern=_MONTH_PATTERN)) -> dict[str, Any]:
        vault = require_unlocked()
        if int(month[:4]) < _MIN_YEAR:
            raise HTTPException(status_code=422, detail="month must be 1900-01 or later")
        events = compute_calendar(vault, today=_today(), month=month)
        return {"month": month, "events": [dataclasses.asdict(e) for e in events]}

    @router.get("/alerts")
    def get_alerts() -> dict[str, Any]:
        vault = require_unlocked()
        return {"items": [dataclasses.asdict(a) for a in list_alert_views(vault)]}

    @router.post("/alerts/{alert_id}/read")
    def post_alert_read(alert_id: str) -> dict[str, Any]:
        vault = require_unlocked()
        with vault.write() as conn:
            changed = Repos(conn).mark_alert_read(alert_id)
        if not changed:
            raise HTTPException(status_code=404, detail="Alert not found or already read")
        return {"ok": True, "alert_id": alert_id}

    @router.post("/alerts/{alert_id}/dismiss")
    def post_alert_dismiss(alert_id: str) -> dict[str, Any]:
        vault = require_unlocked()
        with vault.write() as conn:
            changed = Repos(conn).dismiss_alert(alert_id)
        if not changed:
            raise HTTPException(status_code=404, detail="Alert not found or already dismissed")
        return {"ok": True, "alert_id": alert_id}

    def _rule_kind(kind: str) -> str:
        if kind not in ALERT_RULE_KINDS:
            raise HTTPException(status_code=404, detail="Unknown alert kind")
        return kind

    @router.get("/alert-rules/{kind}")
    def get_alert_rule(kind: str) -> dict[str, Any]:
        vault = require_unlocked()
        with vault.read() as conn:
            rule = effective_rule(Repos(conn), _rule_kind(kind))
        return dataclasses.asdict(rule)

    @router.put("/alert-rules/{kind}")
    def put_alert_rule(kind: str, body: AlertRuleBody) -> dict[str, Any]:
        vault = require_unlocked()
        with vault.write() as conn:
            repos = Repos(conn)
            repos.set_alert_rule(
                _rule_kind(kind), enabled=body.enabled, threshold_cents=body.threshold_cents
            )
            rule = effective_rule(repos, kind)
        return dataclasses.asdict(rule)

    return router
