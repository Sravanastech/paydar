"""QuickBooks .qbo downloads are OFX inside and import like any OFX file."""

from __future__ import annotations

import base64
from pathlib import Path

from fastapi.testclient import TestClient
from paydar.api.http import create_app
from paydar.crypto.envelope import KdfParams
from paydar_contracts.folder import PaydarPaths

_PASS = "qbo-upload-passphrase"  # noqa: S105 - test fixture
_OFX = Path(__file__).resolve().parents[4] / "fixtures/synthetic/synthbank/checking/2026-07.ofx"


def test_qbo_file_uploads_and_imports(tmp_path: Path) -> None:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    client = TestClient(create_app(paths, kdf=KdfParams.TEST), base_url="http://127.0.0.1")
    assert client.post("/api/v1/init", json={"passphrase": _PASS}).status_code == 200
    assert client.post("/api/v1/unlock", json={"passphrase": _PASS}).status_code == 200
    body = base64.b64encode(_OFX.read_bytes()).decode("ascii")
    upload = client.post(
        "/api/v1/inbox/upload", json={"filename": "synthbank-2026-07.qbo", "content_b64": body}
    )
    assert upload.status_code == 200
    scan = client.post(
        "/api/v1/inbox/scan", json={"mode": "retain", "auto_create_accounts": True}
    ).json()
    (outcome,) = scan["outcomes"]
    assert (outcome["status"], outcome["filename"]) == ("imported", "synthbank-2026-07.qbo")
    assert scan["rows_inserted"] > 0
