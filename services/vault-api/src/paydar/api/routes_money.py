"""Tags, notes, splits and monthly budget routes (mounted under /api/v1 by create_app)."""

from __future__ import annotations

import dataclasses
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from paydar.advisor.budgets import (
    assign_budget_month,
    compute_budget_month,
    get_budget_mode,
    get_transaction_splits,
    parse_month,
    set_budget_mode,
    set_budget_rollover,
    set_transaction_splits,
)
from paydar.advisor.transactions import query_transactions, update_transaction
from paydar.crypto.lockstate import VaultLocked
from paydar.ledger.models import SplitError
from paydar.store.repos import NewTransactionSplit, Repos
from paydar.store.vault import Vault

_MAX_SPLITS = 50
_MAX_CENTS = 10**13
_MIN_YEAR = 1900
_MAX_MONTHS_AHEAD = 12


class _StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateTagBody(_StrictBody):
    name: str = Field(min_length=1, max_length=60)


class TransactionTagsBody(_StrictBody):
    tag_ids: list[str] = Field(max_length=50)


class TransactionNoteBody(_StrictBody):
    note: str | None = Field(default=None, max_length=500)


class SplitBody(_StrictBody):
    category_id: str = Field(min_length=1)
    amount_cents: int
    note: str | None = Field(default=None, max_length=500)


class TransactionSplitsBody(_StrictBody):
    splits: list[SplitBody] = Field(max_length=_MAX_SPLITS)


class BudgetAssignBody(_StrictBody):
    assigned_cents: int = Field(ge=0, le=_MAX_CENTS)


class BudgetRolloverBody(_StrictBody):
    rollover: bool


class BudgetModeBody(_StrictBody):
    mode: Literal["category", "zero_based"]


def _check_month_range(month: str) -> None:
    """422 when a well-formed month is before 1900-01 or more than 12 months after today."""
    try:
        year, mon = parse_month(month)
    except ValueError:
        return  # malformed months keep their 400 from the budget layer
    today = datetime.now(UTC).date()
    ahead = (year * 12 + mon) - (today.year * 12 + today.month)
    if year < _MIN_YEAR or ahead > _MAX_MONTHS_AHEAD:
        raise HTTPException(
            status_code=422, detail="month must be 1900-01 or later and at most 12 months ahead"
        )


def _locked() -> HTTPException:
    return HTTPException(status_code=423, detail="Vault is locked")


def build_money_router(require_unlocked: Callable[[], Vault]) -> APIRouter:  # noqa: PLR0915
    """Build the router for tags, notes, splits and budget month/mode routes."""
    router = APIRouter()

    @router.get("/tags")
    def get_tags() -> dict[str, Any]:
        vault = require_unlocked()
        try:
            with vault.read() as conn:
                tags = Repos(conn).list_tags()
        except VaultLocked as exc:
            raise _locked() from exc
        return {"items": [dataclasses.asdict(t) for t in tags]}

    @router.post("/tags")
    def post_tag(body: CreateTagBody) -> dict[str, Any]:
        vault = require_unlocked()
        name = body.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="Tag name is empty")
        try:
            with vault.write() as conn:
                tag = Repos(conn).create_tag(name)
                vault.append_audit(conn, "tag_created", subject_id=tag.tag_id, payload={})
        except VaultLocked as exc:
            raise _locked() from exc
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="Tag already exists") from exc
        return dataclasses.asdict(tag)

    @router.get("/tags/{tag_id}/transactions")
    def get_tag_transactions(tag_id: str, limit: int = 200, offset: int = 0) -> dict[str, Any]:
        vault = require_unlocked()
        try:
            page = query_transactions(vault, tag=tag_id, limit=limit, offset=offset)
        except VaultLocked as exc:
            raise _locked() from exc
        return {
            "items": [dataclasses.asdict(item) for item in page.items],
            "total_count": page.total_count,
            "filtered_net_cents": page.filtered_net_cents,
        }

    def _edit(tx_id: str, **changes: Any) -> dict[str, Any]:
        vault = require_unlocked()
        try:
            tx_view, _, _ = update_transaction(vault, tx_id, **changes)
        except VaultLocked as exc:
            raise _locked() from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"transaction": dataclasses.asdict(tx_view)}

    @router.put("/transactions/{tx_id}/tags")
    def put_transaction_tags(tx_id: str, body: TransactionTagsBody) -> dict[str, Any]:
        return _edit(tx_id, tag_ids=body.tag_ids)

    @router.put("/transactions/{tx_id}/note")
    def put_transaction_note(tx_id: str, body: TransactionNoteBody) -> dict[str, Any]:
        return _edit(tx_id, note=body.note or "")

    @router.get("/transactions/{tx_id}/splits")
    def get_splits(tx_id: str) -> dict[str, Any]:
        vault = require_unlocked()
        try:
            rows = get_transaction_splits(vault, tx_id)
        except VaultLocked as exc:
            raise _locked() from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"tx_id": tx_id, "items": [dataclasses.asdict(r) for r in rows]}

    @router.put("/transactions/{tx_id}/splits")
    def put_splits(tx_id: str, body: TransactionSplitsBody) -> dict[str, Any]:
        vault = require_unlocked()
        splits = [
            NewTransactionSplit(category_id=s.category_id, amount_cents=s.amount_cents, note=s.note)
            for s in body.splits
        ]
        try:
            rows = set_transaction_splits(vault, tx_id, splits)
        except VaultLocked as exc:
            raise _locked() from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (SplitError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"tx_id": tx_id, "items": [dataclasses.asdict(r) for r in rows]}

    @router.get("/budgets/month")
    def get_budget_month(month: str) -> dict[str, Any]:
        vault = require_unlocked()
        _check_month_range(month)
        try:
            view = compute_budget_month(vault, month)
        except VaultLocked as exc:
            raise _locked() from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return dataclasses.asdict(view)

    @router.put("/budgets/month/{month}/{category_id}")
    def put_budget_month(month: str, category_id: str, body: BudgetAssignBody) -> dict[str, Any]:
        vault = require_unlocked()
        _check_month_range(month)
        try:
            assigned = assign_budget_month(vault, category_id, month, body.assigned_cents)
        except VaultLocked as exc:
            raise _locked() from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"category_id": category_id, "month": month, "assigned_cents": assigned}

    @router.put("/budgets/{category_id}/rollover")
    def put_budget_rollover(category_id: str, body: BudgetRolloverBody) -> dict[str, Any]:
        vault = require_unlocked()
        try:
            rollover = set_budget_rollover(vault, category_id, rollover=body.rollover)
        except VaultLocked as exc:
            raise _locked() from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"category_id": category_id, "rollover": rollover}

    @router.get("/budgets/mode")
    def get_mode() -> dict[str, Any]:
        vault = require_unlocked()
        try:
            mode = get_budget_mode(vault)
        except VaultLocked as exc:
            raise _locked() from exc
        return {"mode": mode}

    @router.put("/budgets/mode")
    def put_mode(body: BudgetModeBody) -> dict[str, Any]:
        vault = require_unlocked()
        try:
            mode = set_budget_mode(vault, body.mode)
        except VaultLocked as exc:
            raise _locked() from exc
        return {"mode": mode}

    return router
