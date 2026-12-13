"""`/api/v1` planning routes: goals, forecast, calendar, alerts, alert rules (Wave 1.5-1.7)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from paydar.api.http import create_app
from paydar.crypto.envelope import KdfParams
from paydar.store.repos import NewAccount, NewIngestionLog, NewStatement, Repos
from paydar.store.vault import Vault
from paydar_contracts.folder import PaydarPaths

_PASS = "planning-api-passphrase"  # noqa: S105 - test fixture


def _unlocked_client(tmp_path: Path) -> tuple[TestClient, PaydarPaths]:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    client = TestClient(create_app(paths, kdf=KdfParams.TEST), base_url="http://127.0.0.1")
    assert client.post("/api/v1/init", json={"passphrase": _PASS}).status_code == 200
    assert client.post("/api/v1/unlock", json={"passphrase": _PASS}).status_code == 200
    return client, paths


def test_planning_routes_require_unlock(tmp_path: Path) -> None:
    client, _ = _unlocked_client(tmp_path)
    client.post("/api/v1/lock")
    for path in (
        "/api/v1/goals",
        "/api/v1/forecast",
        "/api/v1/alerts",
        "/api/v1/calendar?month=2026-12",
    ):
        assert client.get(path).status_code == 423


def test_goals_crud_archive_and_contributions(tmp_path: Path) -> None:
    client, _ = _unlocked_client(tmp_path)
    created = client.post(
        "/api/v1/goals",
        json={
            "name": "Trip",
            "kind": "sinking_fund",
            "target_cents": 200_000,
            "target_date": "2030-01-01",
            "monthly_contribution_cents": 5_000,
        },
    )
    assert created.status_code == 200, created.text
    goal = created.json()
    goal_id = goal["goal_id"]
    assert goal["current_cents"] == 0
    assert goal["source"] == "contributions"

    contrib = client.post(
        f"/api/v1/goals/{goal_id}/contributions", json={"month": "2026-11", "amount_cents": 25_000}
    )
    assert contrib.status_code == 200, contrib.text
    assert client.get(f"/api/v1/goals/{goal_id}/contributions").json()["items"] == [
        {"goal_id": goal_id, "month": "2026-11", "amount_cents": 25_000}
    ]
    assert client.get(f"/api/v1/goals/{goal_id}").json()["current_cents"] == 25_000

    updated = client.put(
        f"/api/v1/goals/{goal_id}",
        json={"name": "Big trip", "kind": "sinking_fund", "target_cents": 300_000},
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "Big trip"

    assert [g["goal_id"] for g in client.get("/api/v1/goals").json()["items"]] == [goal_id]
    assert client.post(f"/api/v1/goals/{goal_id}/archive").status_code == 200
    assert client.get("/api/v1/goals").json()["items"] == []
    archived = client.get("/api/v1/goals?include_archived=true").json()["items"]
    assert archived[0]["archived"] is True


def test_goal_validation_and_missing(tmp_path: Path) -> None:
    client, _ = _unlocked_client(tmp_path)
    bad_kind = {"name": "x", "kind": "lottery", "target_cents": 1}
    assert client.post("/api/v1/goals", json=bad_kind).status_code == 422
    zero = {"name": "x", "kind": "savings", "target_cents": 0}
    assert client.post("/api/v1/goals", json=zero).status_code == 422
    bad_link = {"name": "x", "kind": "savings", "target_cents": 1, "linked_account_id": "nope"}
    assert client.post("/api/v1/goals", json=bad_link).status_code == 400
    assert client.get("/api/v1/goals/nope").status_code == 404
    assert client.post("/api/v1/goals/nope/archive").status_code == 404
    bad_month = {"month": "2026-13", "amount_cents": 1}
    assert client.post("/api/v1/goals/nope/contributions", json=bad_month).status_code == 422


def test_forecast_and_calendar_shapes(tmp_path: Path) -> None:
    client, _ = _unlocked_client(tmp_path)
    for days in (30, 90):
        resp = client.get(f"/api/v1/forecast?days={days}")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert len(body["daily"]) == days
        assert set(body) >= {
            "as_of",
            "days",
            "start_balance_cents",
            "low_balance_threshold_cents",
            "first_below_threshold",
            "min_balance_cents",
            "daily",
            "events",
        }
    assert client.get("/api/v1/forecast?days=45").status_code == 422
    cal = client.get("/api/v1/calendar?month=2026-12")
    assert cal.status_code == 200
    assert cal.json() == {"month": "2026-12", "events": []}
    assert client.get("/api/v1/calendar?month=2026-1").status_code == 422


def test_alert_rules_get_put(tmp_path: Path) -> None:
    client, _ = _unlocked_client(tmp_path)
    assert client.get("/api/v1/alert-rules/large_tx").json() == {
        "kind": "large_tx",
        "enabled": True,
        "threshold_cents": 50_000,
    }
    put = client.put("/api/v1/alert-rules/large_tx", json={"enabled": False, "threshold_cents": 1})
    assert put.status_code == 200
    assert client.get("/api/v1/alert-rules/large_tx").json()["enabled"] is False
    assert client.get("/api/v1/alert-rules/bogus").status_code == 404


def test_unlock_refreshes_alerts_and_read_dismiss(tmp_path: Path) -> None:
    client, paths = _unlocked_client(tmp_path)
    client.post("/api/v1/lock")

    vault = Vault.open(paths)
    vault.unlock(_PASS)
    with vault.write() as conn:
        repos = Repos(conn)
        acct = repos.create_account(
            NewAccount(
                display_label="Old",
                institution_key="chase",
                account_class="asset",
                account_type="checking",
                last4="7777",
            )
        )
        repos.upsert_ingestion_log(
            NewIngestionLog(
                file_sha256="c" * 64,
                source_name_hint="old.ofx",
                file_format="ofx",
                parser_id="ofx_v1",
                status="imported",
                lifecycle="imported",
            )
        )
        repos.create_statement(
            NewStatement(
                account_id=acct.account_id,
                file_sha256="c" * 64,
                period_start="2020-01-01",
                period_end="2020-01-31",
                closing_balance_cents=100,
            )
        )
    vault.lock()

    assert client.post("/api/v1/unlock", json={"passphrase": _PASS}).status_code == 200
    items = client.get("/api/v1/alerts").json()["items"]
    assert [(a["kind"], a["ref_id"]) for a in items] == [("statement_due", acct.account_id)]
    assert "7777" in items[0]["message"]
    alert_id = items[0]["alert_id"]

    assert client.post(f"/api/v1/alerts/{alert_id}/read").status_code == 200
    assert client.get("/api/v1/alerts").json()["items"] == []
    assert client.post(f"/api/v1/alerts/{alert_id}/dismiss").status_code == 200
    assert client.post(f"/api/v1/alerts/{alert_id}/dismiss").status_code == 404
    assert client.post("/api/v1/alerts/nope/read").status_code == 404


def test_inbox_scan_refreshes_alerts(tmp_path: Path) -> None:
    client, _ = _unlocked_client(tmp_path)
    resp = client.post("/api/v1/inbox/scan", json={})
    assert resp.status_code == 200, resp.text
    assert client.get("/api/v1/alerts").status_code == 200


def test_inbox_scan_categorizes_imported_transactions(tmp_path: Path) -> None:
    import shutil  # noqa: PLC0415

    client, paths = _unlocked_client(tmp_path)
    fixture = (
        Path(__file__).resolve().parents[4] / "fixtures/synthetic/synthbank/checking/2026-07.ofx"
    )
    shutil.copy(fixture, paths.inbox / fixture.name)
    assert client.post("/api/v1/inbox/scan", json={}).status_code == 200
    txs = client.get("/api/v1/transactions").json()
    rows = txs["items"]
    assert rows
    assert any(r["category_id"] != "uncategorized" for r in rows)


def test_scan_response_fields_match_what_the_ui_reads(tmp_path: Path) -> None:
    """The toast once read result.imported/needs_attention, which the API never returned."""
    import shutil  # noqa: PLC0415

    client, paths = _unlocked_client(tmp_path)
    fixture = (
        Path(__file__).resolve().parents[4] / "fixtures/synthetic/synthbank/checking/2026-07.ofx"
    )
    shutil.copy(fixture, paths.inbox / fixture.name)
    body = client.post("/api/v1/inbox/scan", json={}).json()
    assert {"files_processed", "rows_inserted", "outcomes"} <= set(body)
    assert [o["status"] for o in body["outcomes"]] == ["imported"]

    app_js = (Path(__file__).resolve().parents[2] / "src/paydar/api/static/app.js").read_text(
        "utf-8"
    )
    for field in ("files_processed", "rows_inserted", "outcomes"):
        assert field in app_js
    for stale in ("result.imported", "result.needs_attention", "result.processed"):
        assert stale not in app_js


def test_delete_manual_balance_linked_to_goal_unlinks_goal(tmp_path: Path) -> None:
    client, _ = _unlocked_client(tmp_path)
    item = client.post(
        "/api/advisor/manual-balances",
        json={"label": "HSA", "item_class": "asset", "item_type": "hsa", "balance_cents": 50_000},
    )
    assert item.status_code == 200, item.text
    item_id = item.json()["item_id"]
    goal = client.post(
        "/api/v1/goals",
        json={
            "name": "HSA goal",
            "kind": "savings",
            "target_cents": 100_000,
            "linked_manual_item_id": item_id,
        },
    )
    assert goal.status_code == 200, goal.text
    goal_id = goal.json()["goal_id"]

    deleted = client.delete(f"/api/advisor/manual-balances/{item_id}")
    assert deleted.status_code == 200, deleted.text
    assert client.get(f"/api/v1/goals/{goal_id}").json()["linked_manual_item_id"] is None
    assert client.delete(f"/api/advisor/manual-balances/{item_id}").status_code == 404


def test_delete_manual_balance_other_integrity_error_is_409(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3  # noqa: PLC0415

    client, _ = _unlocked_client(tmp_path)

    def _boom(self: Repos, item_id: str) -> bool:
        raise sqlite3.IntegrityError("FOREIGN KEY constraint failed")

    monkeypatch.setattr(Repos, "delete_manual_balance", _boom)
    assert client.delete("/api/advisor/manual-balances/any").status_code == 409


def test_calendar_rejects_years_before_1900(tmp_path: Path) -> None:
    client, _ = _unlocked_client(tmp_path)
    assert client.get("/api/v1/calendar?month=0000-01").status_code == 422
    assert client.get("/api/v1/calendar?month=1899-12").status_code == 422
    assert client.get("/api/v1/calendar?month=1900-01").status_code == 200


def test_goal_amounts_are_bounded(tmp_path: Path) -> None:
    client, _ = _unlocked_client(tmp_path)
    base = {"name": "x", "kind": "savings"}
    assert client.post("/api/v1/goals", json={**base, "target_cents": 10**13}).status_code == 200
    big = client.post("/api/v1/goals", json={**base, "target_cents": 10**13 + 1})
    assert big.status_code == 422
    huge = client.post(
        "/api/v1/goals", json={**base, "target_cents": 1, "monthly_contribution_cents": 2**70}
    )
    assert huge.status_code == 422
    goal_id = client.get("/api/v1/goals").json()["items"][0]["goal_id"]
    url = f"/api/v1/goals/{goal_id}/contributions"
    for amount, code in ((10**13, 200), (-(10**13), 200), (10**13 + 1, 422), (-(2**70), 422)):
        resp = client.post(url, json={"month": "2026-11", "amount_cents": amount})
        assert resp.status_code == code, amount
