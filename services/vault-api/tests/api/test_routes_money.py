"""HTTP tests for tags, notes, splits and monthly budget routes."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient
from paydar.api.http import create_app
from paydar.crypto.envelope import KdfParams
from paydar.store.repos import (
    NewAccount,
    NewIngestionLog,
    NewStatement,
    NewTransaction,
    Repos,
)
from paydar.store.vault import Vault
from paydar_contracts.folder import PaydarPaths

_PASS = "money-routes-passphrase-1"  # noqa: S105
_V1 = "/api/v1"


def _seed(paths: PaydarPaths) -> None:
    vault = Vault.open(paths)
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
            NewIngestionLog(file_sha256="sha", source_name_hint="chk.ofx", status="imported")
        )
        repos.create_statement(
            NewStatement(
                statement_id="stmt",
                account_id="acct_chk",
                file_sha256="sha",
                period_start="2026-11-01",
                period_end="2026-11-30",
            )
        )
        repos.insert_transactions(
            [
                NewTransaction(
                    tx_id="pay",
                    account_id="acct_chk",
                    statement_id="stmt",
                    tx_date="2026-11-01",
                    post_date="2026-11-01",
                    raw_description="PAYROLL",
                    normalized_merchant="PAYROLL",
                    amount_cents=300_000,
                    dedupe_key="d_pay",
                    category_id="income_paycheck",
                    direction="inflow",
                    needs_review=False,
                ),
                NewTransaction(
                    tx_id="costco",
                    account_id="acct_chk",
                    statement_id="stmt",
                    tx_date="2026-11-04",
                    post_date="2026-11-04",
                    raw_description="COSTCO",
                    normalized_merchant="COSTCO",
                    amount_cents=-12_000,
                    dedupe_key="d_costco",
                    category_id="shopping_lifestyle",
                    direction="outflow",
                    needs_review=False,
                ),
            ]
        )
    vault.lock()


def _client(tmp_path: Path) -> TestClient:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    client = TestClient(create_app(paths, kdf=KdfParams.TEST), base_url="http://127.0.0.1")
    assert client.post(f"{_V1}/init", json={"passphrase": _PASS}).status_code == 200
    _seed(paths)
    assert client.post(f"{_V1}/unlock", json={"passphrase": _PASS}).status_code == 200
    return client


def test_splits_api_round_trip_and_rejects_bad_sum(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert client.get(f"{_V1}/transactions/costco/splits").json() == {
        "tx_id": "costco",
        "items": [],
    }

    bad = client.put(
        f"{_V1}/transactions/costco/splits",
        json={
            "splits": [
                {"category_id": "groceries", "amount_cents": -9_000},
                {"category_id": "restaurants_dining", "amount_cents": -2_000},
            ]
        },
    )
    assert bad.status_code == 400
    wrong_sign = client.put(
        f"{_V1}/transactions/costco/splits",
        json={
            "splits": [
                {"category_id": "groceries", "amount_cents": -14_000},
                {"category_id": "restaurants_dining", "amount_cents": 2_000},
            ]
        },
    )
    assert wrong_sign.status_code == 400
    missing = client.put(
        f"{_V1}/transactions/nope/splits",
        json={"splits": []},
    )
    assert missing.status_code == 404

    ok = client.put(
        f"{_V1}/transactions/costco/splits",
        json={
            "splits": [
                {"category_id": "groceries", "amount_cents": -9_000, "note": "food"},
                {"category_id": "restaurants_dining", "amount_cents": -3_000},
            ]
        },
    )
    assert ok.status_code == 200
    got = client.get(f"{_V1}/transactions/costco/splits").json()["items"]
    assert sorted((s["category_id"], s["amount_cents"]) for s in got) == [
        ("groceries", -9_000),
        ("restaurants_dining", -3_000),
    ]


def test_budget_month_view_api(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert client.get(f"{_V1}/budgets/mode").json() == {"mode": "category"}
    assert (
        client.put(f"{_V1}/budgets/groceries/rollover", json={"rollover": True}).status_code == 409
    )
    assert (
        client.post(f"{_V1}/budgets", json={"category_id": "groceries", "limit_cents": 40_000})
    ).status_code == 200
    put = client.put(f"{_V1}/budgets/month/2026-11/groceries", json={"assigned_cents": 50_000})
    assert put.status_code == 200
    assert (
        client.put(f"{_V1}/budgets/groceries/rollover", json={"rollover": True}).json()["rollover"]
        is True
    )
    client.put(
        f"{_V1}/transactions/costco/splits",
        json={
            "splits": [
                {"category_id": "groceries", "amount_cents": -9_000},
                {"category_id": "restaurants_dining", "amount_cents": -3_000},
            ]
        },
    )

    view = client.get(f"{_V1}/budgets/month", params={"month": "2026-11"}).json()
    assert view["month"] == "2026-11"
    assert view["mode"] == "category"
    assert view["ready_to_assign_cents"] is None
    groceries = next(c for c in view["categories"] if c["category_id"] == "groceries")
    assert groceries["assigned_cents"] == 50_000
    assert groceries["carry_cents"] == 0
    assert groceries["spent_cents"] == 9_000
    assert groceries["available_cents"] == 41_000
    assert groceries["rollover"] is True

    assert client.put(f"{_V1}/budgets/mode", json={"mode": "zero_based"}).status_code == 200
    zb = client.get(f"{_V1}/budgets/month", params={"month": "2026-11"}).json()
    assert zb["mode"] == "zero_based"
    assert zb["ready_to_assign_cents"] == 300_000 - 50_000

    assert client.get(f"{_V1}/budgets/month", params={"month": "2026-1"}).status_code == 400
    assert client.put(f"{_V1}/budgets/mode", json={"mode": "envelopes"}).status_code == 422
    assert (
        client.put(
            f"{_V1}/budgets/month/2026-11/groceries", json={"assigned_cents": -1}
        ).status_code
        == 422
    )
    # Legacy /budgets shape is unchanged.
    assert client.get(f"{_V1}/budgets").status_code == 200


def test_tags_and_note_api(tmp_path: Path) -> None:
    client = _client(tmp_path)
    created = client.post(f"{_V1}/tags", json={"name": "trip"})
    assert created.status_code == 200
    tag_id = created.json()["tag_id"]
    assert client.post(f"{_V1}/tags", json={"name": "trip"}).status_code == 409
    assert client.get(f"{_V1}/tags").json()["items"] == [{"tag_id": tag_id, "name": "trip"}]

    tagged = client.put(f"{_V1}/transactions/costco/tags", json={"tag_ids": [tag_id]})
    assert tagged.status_code == 200
    assert tagged.json()["transaction"]["tags"] == ["trip"]
    note = client.put(f"{_V1}/transactions/costco/note", json={"note": "bulk run"})
    assert note.json()["transaction"]["note"] == "bulk run"

    listing = client.get(f"{_V1}/tags/{tag_id}/transactions").json()
    assert [t["tx_id"] for t in listing["items"]] == ["costco"]
    assert client.get(f"{_V1}/transactions").json()["items"][0]["tags"] == ["trip"]


def _month_offset(months: int) -> str:
    today = date.today()
    year, mon = divmod(today.year * 12 + today.month - 1 + months, 12)
    return f"{year:04d}-{mon + 1:02d}"


def test_budget_month_range_is_bounded(tmp_path: Path) -> None:
    client = _client(tmp_path)
    ok_month = _month_offset(12)
    far_month = _month_offset(13)
    assert client.get(f"{_V1}/budgets/month", params={"month": ok_month}).status_code == 200
    for bad in (far_month, "1899-12", "0000-01"):
        assert client.get(f"{_V1}/budgets/month", params={"month": bad}).status_code == 422, bad
        put = client.put(f"{_V1}/budgets/month/{bad}/groceries", json={"assigned_cents": 1})
        assert put.status_code == 422, bad


def test_budget_assigned_cents_is_bounded(tmp_path: Path) -> None:
    client = _client(tmp_path)
    url = f"{_V1}/budgets/month/2026-11/groceries"
    assert client.put(url, json={"assigned_cents": 10**13}).status_code == 200
    assert client.put(url, json={"assigned_cents": 10**13 + 1}).status_code == 422
    assert client.put(url, json={"assigned_cents": 2**70}).status_code == 422
