"""'Which account is this?' flow: files whose account can't be told are listed and assigned."""

from __future__ import annotations

import base64
import io
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from paydar.api import routes_inbox
from paydar.api.http import create_app
from paydar.crypto.envelope import KdfParams
from paydar.store.vault import Vault
from paydar_contracts.folder import PaydarPaths
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

_PASS = "awaiting-api-passphrase"  # noqa: S105 - test fixture

# A bank the parser knows nothing about, whose statement never says checking or savings.
_LINES = [
    "Example Mutual Statement",
    "Statement Period: 11/01/2026 - 11/30/2026",
    "Opening Balance: $100.00",
    "Closing Balance: $90.00",
    "11/05/2026 COFFEE SHOP -$10.00",
]


def _client(tmp_path: Path) -> TestClient:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    client = TestClient(create_app(paths, kdf=KdfParams.TEST), base_url="http://127.0.0.1")
    assert client.post("/api/v1/init", json={"passphrase": _PASS}).status_code == 200
    assert client.post("/api/v1/unlock", json={"passphrase": _PASS}).status_code == 200
    return client


def _pdf(lines: list[str]) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    y = 750
    c.setFont("Helvetica", 10)
    for line in lines:
        c.drawString(50, y, line)
        y -= 16
    c.showPage()
    c.save()
    return buf.getvalue()


def _upload_and_scan(client: TestClient, name: str, lines: list[str]) -> dict[str, Any]:
    up = client.post(
        "/api/v1/inbox/upload",
        json={"filename": name, "content_b64": base64.b64encode(_pdf(lines)).decode("ascii")},
    )
    assert up.status_code == 200
    scan = client.post("/api/v1/inbox/scan", json={"mode": "retain", "auto_create_accounts": True})
    assert scan.status_code == 200
    body: dict[str, Any] = scan.json()
    return body


def test_awaiting_requires_unlock(tmp_path: Path) -> None:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    client = TestClient(create_app(paths, kdf=KdfParams.TEST), base_url="http://127.0.0.1")
    assert client.get("/api/v1/inbox/awaiting").status_code == 423


def test_unknown_type_is_listed_then_assigned_to_a_new_account(tmp_path: Path) -> None:
    client = _client(tmp_path)
    _upload_and_scan(client, "mystery.pdf", _LINES)

    listing = client.get("/api/v1/inbox/awaiting").json()
    assert len(listing["items"]) == 1
    item = listing["items"][0]
    assert item["guessed_type"] == "checking"
    assert item["type_is_guess"] is True
    assert item["period_end"] == "2026-11-30"
    assert "mystery" not in str(item)  # file names are never echoed back

    res = client.post(
        f"/api/v1/inbox/awaiting/{item['file_id']}/assign",
        json={"new_account": {"display_label": "Example Savings", "account_type": "savings"}},
    )
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "imported"
    assert client.get("/api/v1/inbox/awaiting").json()["items"] == []


def test_assign_to_existing_account(tmp_path: Path) -> None:
    client = _client(tmp_path)
    created = client.post(
        "/api/v1/accounts",
        json={
            "display_label": "My Savings",
            "institution_key": "examplemutual",
            "account_type": "savings",
        },
    )
    assert created.status_code in (200, 201), created.text
    account_id = created.json()["account_id"]
    _upload_and_scan(client, "mystery.pdf", _LINES)
    item = client.get("/api/v1/inbox/awaiting").json()["items"][0]

    res = client.post(
        f"/api/v1/inbox/awaiting/{item['file_id']}/assign", json={"account_id": account_id}
    )
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "imported"


def test_assign_rejects_bad_requests(tmp_path: Path) -> None:
    client = _client(tmp_path)
    _upload_and_scan(client, "mystery.pdf", _LINES)
    item = client.get("/api/v1/inbox/awaiting").json()["items"][0]
    url = f"/api/v1/inbox/awaiting/{item['file_id']}/assign"
    assert client.post(url, json={}).status_code == 422
    assert client.post(url, json={"account_id": "nope"}).status_code == 404
    assert (
        client.post(
            "/api/v1/inbox/awaiting/" + "0" * 64 + "/assign", json={"account_id": "x"}
        ).status_code
        == 404
    )


def test_status_reports_needs_attention_and_home_when_unlocked(tmp_path: Path) -> None:
    client = _client(tmp_path)
    attention = tmp_path / "home" / "Needs Attention"
    (attention / "bad.pdf").write_bytes(b"x")
    (attention / "bad.pdf.README.txt").write_text("why", encoding="utf-8")
    body = client.get("/api/v1/status").json()
    assert body["needs_attention_count"] == 1
    assert body["paydar_home"] == str((tmp_path / "home").resolve()) or body[
        "paydar_home"
    ].endswith("home")


def test_assign_to_a_closed_account_is_refused(tmp_path: Path) -> None:

    client = _client(tmp_path)
    created = client.post(
        "/api/v1/accounts",
        json={
            "display_label": "Old",
            "institution_key": "examplemutual",
            "account_type": "savings",
        },
    )
    account_id = created.json()["account_id"]
    _upload_and_scan(client, "mystery.pdf", _LINES)
    item = client.get("/api/v1/inbox/awaiting").json()["items"][0]

    assert client.post("/api/v1/lock").status_code == 200
    vault = Vault.open(PaydarPaths(tmp_path / "home"))
    vault.unlock(_PASS)
    with vault.write() as conn:
        conn.execute("UPDATE accounts SET is_active = 0 WHERE account_id = ?", (account_id,))
    vault.lock()
    assert client.post("/api/v1/unlock", json={"passphrase": _PASS}).status_code == 200

    res = client.post(
        f"/api/v1/inbox/awaiting/{item['file_id']}/assign", json={"account_id": account_id}
    )
    assert res.status_code == 409
    assert len(client.get("/api/v1/inbox/awaiting").json()["items"]) == 1


def _accounts_count(client: TestClient) -> int:
    return len(client.get("/api/v1/inbox/awaiting").json()["accounts"])


def test_failed_placement_leaves_no_new_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(tmp_path)
    _upload_and_scan(client, "mystery.pdf", _LINES)
    item = client.get("/api/v1/inbox/awaiting").json()["items"][0]
    before = _accounts_count(client)
    real = routes_inbox.import_parsed_in

    def parks(*args: Any, **kwargs: Any) -> Any:
        out = real(*args, **kwargs)
        return out.model_copy(update={"status": "awaiting_account"})

    monkeypatch.setattr(routes_inbox, "import_parsed_in", parks)
    res = client.post(
        f"/api/v1/inbox/awaiting/{item['file_id']}/assign",
        json={"new_account": {"display_label": "Never", "account_type": "savings"}},
    )
    assert res.status_code == 409
    assert _accounts_count(client) == before
    assert len(client.get("/api/v1/inbox/awaiting").json()["items"]) == 1


def test_second_assign_of_the_same_file_is_refused(tmp_path: Path) -> None:
    client = _client(tmp_path)
    _upload_and_scan(client, "mystery.pdf", _LINES)
    item = client.get("/api/v1/inbox/awaiting").json()["items"][0]
    url = f"/api/v1/inbox/awaiting/{item['file_id']}/assign"
    body = {"new_account": {"display_label": "Once", "account_type": "savings"}}
    assert client.post(url, json=body).status_code == 200
    before = _accounts_count(client)
    assert client.post(url, json=body).status_code == 404
    assert _accounts_count(client) == before


def test_assign_records_the_owner_choice_and_absorb_archives_the_file(tmp_path: Path) -> None:
    client = _client(tmp_path)
    _upload_and_scan(client, "mystery.pdf", _LINES)
    item = client.get("/api/v1/inbox/awaiting").json()["items"][0]
    res = client.post(
        f"/api/v1/inbox/awaiting/{item['file_id']}/assign",
        json={
            "new_account": {"display_label": "Mutual", "account_type": "savings"},
            "inbox_mode": "absorb",
        },
    )
    assert res.status_code == 200 and res.json()["status"] == "imported"
    paths = PaydarPaths(tmp_path / "home")
    assert not any(p.is_file() and p.suffix == ".pdf" for p in paths.inbox.rglob("*"))

    assert client.post("/api/v1/lock").status_code == 200
    vault = Vault.open(paths)
    vault.unlock(_PASS)
    with vault.read() as conn:
        rows = conn.execute(
            "SELECT payload_json FROM audit_events WHERE event_type = 'file_account_assigned' "
            "AND subject_id = ?",
            (item["file_id"],),
        ).fetchall()
    vault.lock()
    assert len(rows) == 1 and res.json()["account_id"] in rows[0][0]
