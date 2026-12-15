"""GET /investments: each account's newest holdings and their total."""

from __future__ import annotations

import base64
from pathlib import Path

from fastapi.testclient import TestClient
from paydar.api.http import create_app
from paydar.crypto.envelope import KdfParams
from paydar_contracts.folder import PaydarPaths

_PASS = "investments-api-passphrase"  # noqa: S105 - test fixture
_QFX = Path(__file__).resolve().parents[4] / "fixtures/synthetic/synthbroker/brokerage/2026-07.qfx"


def test_investments_endpoint(tmp_path: Path) -> None:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    client = TestClient(create_app(paths, kdf=KdfParams.TEST), base_url="http://127.0.0.1")
    assert client.get("/api/v1/investments").status_code == 423
    client.post("/api/v1/init", json={"passphrase": _PASS})
    client.post("/api/v1/unlock", json={"passphrase": _PASS})
    assert client.get("/api/v1/investments").json() == {"total_cents": 0, "accounts": []}

    body = base64.b64encode(_QFX.read_bytes()).decode("ascii")
    client.post("/api/v1/inbox/upload", json={"filename": "broker-07.qfx", "content_b64": body})
    client.post("/api/v1/inbox/scan", json={"mode": "retain", "auto_create_accounts": True})
    out = client.get("/api/v1/investments").json()
    assert out["total_cents"] == 612_849
    (acct,) = out["accounts"]
    assert (acct["account_type"], acct["as_of"], acct["recon_status"]) == (
        "brokerage",
        "2026-07-31",
        "reconciled",
    )
    assert [h["symbol"] for h in acct["holdings"]] == ["EXTMX", "EXMP", None]
