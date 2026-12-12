"""`/api/v1` is the stable contract (mobile project); `/api/*` stays as a hidden alias for one release."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
from paydar.api.http import create_app, export_openapi
from paydar.crypto.envelope import KdfParams
from paydar_contracts.folder import PaydarPaths

VAULT_API_ROOT = Path(__file__).resolve().parents[2]
OPENAPI_FILE = VAULT_API_ROOT / "openapi-v1.json"


def _client(tmp_path: Path) -> TestClient:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    return TestClient(create_app(paths, kdf=KdfParams.TEST), base_url="http://127.0.0.1")


def test_v1_and_legacy_alias_serve_same_route(tmp_path: Path) -> None:
    client = _client(tmp_path)
    v1 = client.get("/api/v1/status")
    legacy = client.get("/api/status")
    assert v1.status_code == 200
    assert v1.json() == legacy.json()


def test_openapi_lists_only_v1_paths(tmp_path: Path) -> None:
    schema = export_openapi(PaydarPaths(tmp_path / "home"))
    paths = list(schema["paths"])
    assert paths
    assert all(p.startswith("/api/v1/") for p in paths)


def test_openapi_not_served_over_http(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert client.get("/openapi.json").status_code == 404
    assert client.get("/docs").status_code == 404


def test_committed_openapi_contract_matches_code(tmp_path: Path) -> None:
    schema = export_openapi(PaydarPaths(tmp_path / "home"))
    committed = json.loads(OPENAPI_FILE.read_text(encoding="utf-8"))
    assert committed == schema, (
        "API changed: run `paydar openapi > services/vault-api/openapi-v1.json`"
    )


# --- DNS-rebinding / CSRF / clickjacking guard (Phase F High, 2026-12-12) ---


def test_foreign_host_header_rejected(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert client.get("/api/v1/status", headers={"Host": "evil.com:3000"}).status_code == 403
    assert client.get("/", headers={"Host": "evil.com"}).status_code == 403


def test_loopback_hosts_allowed(tmp_path: Path) -> None:
    client = _client(tmp_path)
    for host in ("127.0.0.1:3000", "localhost:3000", "[::1]:3000", "localhost"):
        assert client.get("/api/v1/status", headers={"Host": host}).status_code == 200


def test_cross_origin_unsafe_request_rejected(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert client.post("/api/v1/lock", headers={"Origin": "http://evil.com"}).status_code == 403
    assert client.post("/api/v1/lock", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403


def test_same_origin_unsafe_request_allowed(tmp_path: Path) -> None:
    client = _client(tmp_path)
    resp = client.post(
        "/api/v1/lock",
        headers={
            "Host": "127.0.0.1:3000",
            "Origin": "http://127.0.0.1:3000",
            "Sec-Fetch-Site": "same-origin",
        },
    )
    assert resp.status_code != 403


def test_ui_cannot_be_framed(tmp_path: Path) -> None:
    resp = _client(tmp_path).get("/api/v1/status")
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert "frame-ancestors 'none'" in resp.headers["Content-Security-Policy"]


def test_other_local_port_origin_rejected(tmp_path: Path) -> None:
    client = _client(tmp_path)
    resp = client.post(
        "/api/v1/lock",
        headers={"Host": "127.0.0.1:3000", "Origin": "http://localhost:5173"},
    )
    assert resp.status_code == 403


# --- Phase F Lows (2026-12-12) ---


def test_init_rejects_short_passphrase(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert client.post("/api/v1/init", json={"passphrase": "short-pass1"}).status_code == 422


def test_upload_body_capped_before_decode() -> None:
    import pytest  # noqa: PLC0415
    from paydar.api.http import UploadStatementBody  # noqa: PLC0415
    from pydantic import ValidationError  # noqa: PLC0415

    with pytest.raises(ValidationError):
        UploadStatementBody(filename="a.ofx", content_b64="A" * 40_000_000)


def test_serve_disables_access_log(tmp_path: Path, monkeypatch: object) -> None:
    import pytest  # noqa: PLC0415
    import uvicorn  # noqa: PLC0415
    from paydar.api.cli import main  # noqa: PLC0415

    assert isinstance(monkeypatch, pytest.MonkeyPatch)
    seen: dict[str, object] = {}
    monkeypatch.setattr(uvicorn, "run", lambda *_a, **kw: seen.update(kw))
    assert main(["serve", "--home", str(tmp_path / "h")]) == 0
    assert seen.get("access_log") is False


def test_serve_prints_home_and_inbox(tmp_path: Path, capsys: object, monkeypatch: object) -> None:
    import pytest  # noqa: PLC0415
    import uvicorn  # noqa: PLC0415
    from paydar.api.cli import main  # noqa: PLC0415

    assert isinstance(monkeypatch, pytest.MonkeyPatch)
    assert isinstance(capsys, pytest.CaptureFixture)
    monkeypatch.setattr(uvicorn, "run", lambda *_a, **_kw: None)
    home = tmp_path / "h"
    assert main(["serve", "--home", str(home)]) == 0
    out = capsys.readouterr().out
    assert f"Paydar home: {home.resolve()}" in out
    assert str(home.resolve() / "Inbox") in out


def test_ui_init_min_length_matches_server() -> None:
    import re  # noqa: PLC0415

    from paydar.api.http import InitBody  # noqa: PLC0415

    js = (VAULT_API_ROOT / "src" / "paydar" / "api" / "static" / "app.js").read_text("utf-8")
    match = re.search(r"const MIN_INIT_PASSPHRASE_LENGTH = (\d+);", js)
    assert match is not None
    server_min = next(
        m.min_length
        for m in InitBody.model_fields["passphrase"].metadata
        if hasattr(m, "min_length")
    )
    assert int(match.group(1)) == server_min
