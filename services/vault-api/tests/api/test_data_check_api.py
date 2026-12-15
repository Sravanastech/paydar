"""Data Check over HTTP: runs after every scan that brings data in, and on demand."""

from __future__ import annotations

import base64
import io
from pathlib import Path

from fastapi.testclient import TestClient
from paydar.api.http import create_app
from paydar.crypto.envelope import KdfParams
from paydar_contracts.folder import PaydarPaths
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

_PASS = "data-check-passphrase"  # noqa: S105 - test fixture


def _pdf(lines: list[str]) -> str:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    y = 750
    for line in lines:
        c.drawString(50, y, line)
        y -= 16
    c.showPage()
    c.save()
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _month(period: str, opening: str, closing: str, row: str) -> str:
    return _pdf(
        [
            "SynthBank Checking Statement",
            "Account Number: XXXX-6789",
            f"Statement Period: {period}",
            f"Opening Balance: {opening}",
            f"Closing Balance: {closing}",
            row,
        ]
    )


def test_locked_vault_is_refused(tmp_path: Path) -> None:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    client = TestClient(create_app(paths, kdf=KdfParams.TEST), base_url="http://127.0.0.1")
    assert client.get("/api/v1/data-check").status_code == 423


def test_scan_reports_check_and_endpoint_explains_it(tmp_path: Path) -> None:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    client = TestClient(create_app(paths, kdf=KdfParams.TEST), base_url="http://127.0.0.1")
    assert client.post("/api/v1/init", json={"passphrase": _PASS}).status_code == 200
    assert client.post("/api/v1/unlock", json={"passphrase": _PASS}).status_code == 200

    empty = client.post("/api/v1/inbox/scan", json={"mode": "retain"}).json()
    assert empty["data_check"] is None  # nothing new, nothing to check

    for name, body in (
        (
            "jul.pdf",
            _month("07/01/2026 - 07/31/2026", "$100.00", "$90.00", "07/03/2026 CAFE -$10.00"),
        ),
        (
            "aug.pdf",
            _month("08/01/2026 - 08/31/2026", "$95.00", "$75.00", "08/03/2026 CAFE -$20.00"),
        ),
    ):
        assert (
            client.post(
                "/api/v1/inbox/upload", json={"filename": name, "content_b64": body}
            ).status_code
            == 200
        )
    scan = client.post(
        "/api/v1/inbox/scan", json={"mode": "retain", "auto_create_accounts": True}
    ).json()
    assert sorted(o["filename"] for o in scan["outcomes"]) == ["aug.pdf", "jul.pdf"]
    assert scan["data_check"]["status"] == "red"
    assert scan["data_check"]["counts"]["balance_chain_breaks"] == 1

    full = client.get("/api/v1/data-check").json()
    assert full["status"] == "red"
    (acct,) = full["accounts"]
    assert acct["chain_breaks"] == [
        {"prev_end": "2026-07-31", "next_start": "2026-08-01", "delta_cents": 500}
    ]
    assert full["summary"][0].startswith("Data Check: RED")
