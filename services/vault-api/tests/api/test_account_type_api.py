"""PATCH /accounts/{id}: correct an account's type from the app."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from paydar.api.http import create_app
from paydar.crypto.envelope import KdfParams
from paydar_contracts.folder import PaydarPaths

_PASS = "account-type-api-passphrase"  # noqa: S105 - test fixture


def test_patch_account_type(tmp_path: Path) -> None:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    client = TestClient(create_app(paths, kdf=KdfParams.TEST), base_url="http://127.0.0.1")
    assert client.patch("/api/v1/accounts/x", json={"account_type": "brokerage"}).status_code == 423
    client.post("/api/v1/init", json={"passphrase": _PASS})
    client.post("/api/v1/unlock", json={"passphrase": _PASS})
    acct = client.post(
        "/api/v1/accounts",
        json={
            "display_label": "Fidelity Checking ••••1234",
            "institution_key": "fidelity",
            "account_type": "checking",
            "last4": "1234",
        },
    ).json()
    url = f"/api/v1/accounts/{acct['account_id']}"

    out = client.patch(url, json={"account_type": "brokerage"})
    assert out.status_code == 200
    assert (out.json()["account_type"], out.json()["display_label"]) == (
        "brokerage",
        "Fidelity Brokerage ••••1234",
    )
    assert client.patch(url, json={"account_type": "credit_card"}).status_code == 409
    assert client.patch(url, json={"account_type": "stocks"}).status_code == 422
    missing = client.patch("/api/v1/accounts/nope", json={"account_type": "savings"})
    assert missing.status_code == 404
