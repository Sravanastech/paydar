"""GET /trends returns both series and bounds the window."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from paydar.api.http import create_app
from paydar.crypto.envelope import KdfParams
from paydar_contracts.folder import PaydarPaths

_PASS = "trends-api-passphrase"  # noqa: S105 - test fixture


def test_trends_endpoint(tmp_path: Path) -> None:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    client = TestClient(create_app(paths, kdf=KdfParams.TEST), base_url="http://127.0.0.1")
    assert client.get("/api/v1/trends").status_code == 423
    client.post("/api/v1/init", json={"passphrase": _PASS})
    client.post("/api/v1/unlock", json={"passphrase": _PASS})
    assert client.get("/api/v1/trends").json() == {"net_worth": [], "cash_flow": []}
    assert client.get("/api/v1/trends?months=0").status_code == 422
    assert client.get("/api/v1/trends?months=37").status_code == 422
