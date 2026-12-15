"""SaveTrack over HTTP: set the template once, then each update writes a dated copy."""

from __future__ import annotations

import base64
import stat
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient
from paydar.api.http import create_app
from paydar.crypto.envelope import KdfParams
from paydar_contracts.folder import PaydarPaths

_PASS = "savetrack-api-passphrase"  # noqa: S105 - test fixture
_OFX = Path(__file__).resolve().parents[4] / "fixtures/synthetic/synthbank/checking/2026-07.ofx"


def _template(path: Path) -> Path:
    cells = '<c r="A3" t="str"><v>INCOME ACCOUNTS</v></c><c r="C3" t="str"><v>Jul-26</v></c>'
    sheet = (
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData><row r="3">{cells}</row><row r="4"><c r="A4" t="str"><v>Checking</v></c>'
        '</row><row r="5"><c r="A5" t="str"><v>EXPENSE ACCOUNTS</v></c></row></sheetData>'
        "</worksheet>"
    )
    with zipfile.ZipFile(path, "w") as book:
        book.writestr("xl/worksheets/sheet1.xml", sheet)
    return path


def test_set_template_then_update(tmp_path: Path) -> None:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    client = TestClient(create_app(paths, kdf=KdfParams.TEST), base_url="http://127.0.0.1")
    assert client.get("/api/v1/savetrack").status_code == 423
    assert client.post("/api/v1/init", json={"passphrase": _PASS}).status_code == 200
    assert client.post("/api/v1/unlock", json={"passphrase": _PASS}).status_code == 200
    body = base64.b64encode(_OFX.read_bytes()).decode("ascii")
    client.post("/api/v1/inbox/upload", json={"filename": "synthbank-07.ofx", "content_b64": body})
    client.post("/api/v1/inbox/scan", json={"mode": "retain", "auto_create_accounts": True})

    assert client.get("/api/v1/savetrack").json() == {"template_name": None}
    assert client.post("/api/v1/savetrack").status_code == 409
    not_xlsx = tmp_path / "notes.txt"
    not_xlsx.write_text("x")
    for bad in (str(not_xlsx), str(tmp_path / "missing.xlsx")):
        assert client.put("/api/v1/savetrack", json={"template_path": bad}).status_code == 400

    (tmp_path / "docs").mkdir()
    template = _template(tmp_path / "docs" / "savetrack-template.xlsx")
    put = client.put("/api/v1/savetrack", json={"template_path": str(template)})
    assert put.json() == {"template_name": "savetrack-template.xlsx"}
    assert client.get("/api/v1/savetrack").json() == {"template_name": "savetrack-template.xlsx"}

    out = client.post("/api/v1/savetrack").json()
    saved = template.parent / out["filename"]
    assert out["filename"].startswith("savetrack-") and saved.is_file()
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    assert out["accounts_by_row"] == {"Checking": 1}
    assert out["months_filled"] == 1
