"""People and holder-review HTTP routes (Wave 1.2): CRUD and the "Who is this?" resolve flow."""

from __future__ import annotations

import base64
import io
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from paydar.api.http import create_app
from paydar.crypto.envelope import KdfParams
from paydar_contracts.folder import PaydarPaths
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

_PASS = "people-api-passphrase"  # noqa: S105 - test fixture


def _client(tmp_path: Path) -> TestClient:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    client = TestClient(create_app(paths, kdf=KdfParams.TEST), base_url="http://127.0.0.1")
    assert client.post("/api/v1/init", json={"passphrase": _PASS}).status_code == 200
    assert client.post("/api/v1/unlock", json={"passphrase": _PASS}).status_code == 200
    return client


def _pdf(names: tuple[str, ...], last4: str) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    y = 750
    c.setFont("Helvetica", 10)
    lines = [
        "Chase Total Checking",
        *names,
        "123 MAIN ST",
        "SPRINGFIELD IL 62701",
        f"Account Number: XXXX-{last4}",
        "Statement Period: 07/01/2026 - 07/31/2026",
        "Opening Balance: $1,000.00",
        "Closing Balance: $1,500.00",
        "07/05/2026 ACME CORP PAYROLL $500.00",
    ]
    for line in lines:
        c.drawString(50, y, line)
        y -= 16
    c.showPage()
    c.save()
    return buf.getvalue()


def _park(client: TestClient, names: tuple[str, ...], last4: str = "1111") -> dict[str, Any]:
    upload = client.post(
        "/api/v1/inbox/upload",
        json={
            "filename": f"chase_{last4}.pdf",
            "content_b64": base64.b64encode(_pdf(names, last4)).decode("ascii"),
        },
    )
    assert upload.status_code == 200
    scan = client.post("/api/v1/inbox/scan", json={"mode": "retain", "auto_create_accounts": True})
    assert scan.status_code == 200
    body: dict[str, Any] = scan.json()
    return body


def test_people_routes_require_unlock(tmp_path: Path) -> None:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    client = TestClient(create_app(paths, kdf=KdfParams.TEST), base_url="http://127.0.0.1")
    assert client.get("/api/v1/people").status_code == 423
    assert client.get("/api/v1/holder-review").status_code == 423


def test_people_crud(tmp_path: Path) -> None:
    client = _client(tmp_path)
    seeded = client.get("/api/v1/people").json()["people"]
    assert [p["relationship"] for p in seeded] == ["self"]
    me = seeded[0]

    created = client.post(
        "/api/v1/people",
        json={"display_name": "Kiddo", "relationship": "child", "include_in_totals": True},
    )
    assert created.status_code == 200
    person = created.json()
    assert person["display_name"] == "Kiddo"
    assert person["include_in_totals"] is True

    dup_self = client.post("/api/v1/people", json={"display_name": "Me2", "relationship": "self"})
    assert dup_self.status_code == 409
    bad_rel = client.post("/api/v1/people", json={"display_name": "X", "relationship": "boss"})
    assert bad_rel.status_code == 422

    patched = client.patch(
        f"/api/v1/people/{person['person_id']}", json={"include_in_totals": False}
    )
    assert patched.status_code == 200
    assert patched.json()["include_in_totals"] is False
    assert patched.json()["display_name"] == "Kiddo"
    assert client.patch("/api/v1/people/nope", json={"display_name": "Y"}).status_code == 404

    listed = client.get("/api/v1/people").json()["people"]
    assert [p["person_id"] for p in listed] == [me["person_id"], person["person_id"]]


def test_holder_review_resolve_flow(tmp_path: Path) -> None:
    client = _client(tmp_path)
    me = client.get("/api/v1/people").json()["people"][0]
    scan = _park(client, ("JANE Q SAMPLE", "JOHN R SAMPLE JR"))
    assert [o["status"] for o in scan["outcomes"]] == ["holder_review"]
    assert scan["rows_inserted"] == 0
    assert "SAMPLE" not in str(scan)

    review = client.get("/api/v1/holder-review")
    assert review.status_code == 200
    items = review.json()["items"]
    assert len(items) == 1
    item = items[0]
    assert item["institution_key"] == "chase"
    assert item["last4"] == "1111"
    assert [n["name"] for n in item["detected_names"]] == ["JANE Q SAMPLE", "JOHN R SAMPLE JR"]
    assert all(n["person_id"] is None for n in item["detected_names"])
    statement_id = item["statement_id"]

    # Every unknown name must be mapped.
    partial = client.post(
        f"/api/v1/holder-review/{statement_id}/resolve",
        json={"mappings": [{"name": "JANE Q SAMPLE", "person_id": me["person_id"]}]},
    )
    assert partial.status_code == 400
    # A mapping must name exactly one target.
    both = client.post(
        f"/api/v1/holder-review/{statement_id}/resolve",
        json={"mappings": [{"name": "JANE Q SAMPLE"}]},
    )
    assert both.status_code == 422

    resolved = client.post(
        f"/api/v1/holder-review/{statement_id}/resolve",
        json={
            "mappings": [
                {"name": "JANE Q SAMPLE", "person_id": me["person_id"]},
                {
                    "name": "JOHN R SAMPLE JR",
                    "new_person": {
                        "display_name": "Partner",
                        "relationship": "partner",
                        "include_in_totals": False,
                    },
                },
            ]
        },
    )
    assert resolved.status_code == 200
    body = resolved.json()
    assert body["status"] == "imported"
    assert body["rows_inserted"] == 1

    assert client.get("/api/v1/holder-review").json() == {"items": []}
    people = client.get("/api/v1/people").json()["people"]
    assert {p["display_name"] for p in people} == {"Me", "Partner"}
    again = client.post(f"/api/v1/holder-review/{statement_id}/resolve", json={"mappings": []})
    assert again.status_code == 404
    dash = client.get("/api/v1/dashboard?period=all").json()
    assert dash["income_cents"] == 50_000

    # The aliases are remembered: the same names on a new statement link without asking.
    rescan = _park(client, ("JANE Q SAMPLE", "JOHN R SAMPLE JR"), last4="2222")
    assert [o["status"] for o in rescan["outcomes"] if o["rows_inserted"]] == ["imported"]
    assert client.get("/api/v1/holder-review").json() == {"items": []}


def test_resolve_unknown_person_id_rejected(tmp_path: Path) -> None:
    client = _client(tmp_path)
    _park(client, ("JANE Q SAMPLE",))
    statement_id = client.get("/api/v1/holder-review").json()["items"][0]["statement_id"]
    resp = client.post(
        f"/api/v1/holder-review/{statement_id}/resolve",
        json={"mappings": [{"name": "JANE Q SAMPLE", "person_id": "missing"}]},
    )
    assert resp.status_code == 404
    assert len(client.get("/api/v1/holder-review").json()["items"]) == 1


def test_absorb_parked_file_is_archived_after_resolve(tmp_path: Path) -> None:
    from paydar.store.repos import Repos  # noqa: PLC0415
    from paydar.store.vault import Vault  # noqa: PLC0415

    client = _client(tmp_path)
    me = client.get("/api/v1/people").json()["people"][0]
    upload = client.post(
        "/api/v1/inbox/upload",
        json={
            "filename": "chase_3333.pdf",
            "content_b64": base64.b64encode(_pdf(("JANE Q SAMPLE",), "3333")).decode("ascii"),
        },
    )
    assert upload.status_code == 200
    scan = client.post("/api/v1/inbox/scan", json={"mode": "absorb", "auto_create_accounts": True})
    assert [o["status"] for o in scan.json()["outcomes"]] == ["holder_review"]
    inbox = tmp_path / "home" / "Inbox"
    parked = [p for p in inbox.rglob("*.pdf")]
    assert len(parked) == 1

    statement_id = client.get("/api/v1/holder-review").json()["items"][0]["statement_id"]
    resolved = client.post(
        f"/api/v1/holder-review/{statement_id}/resolve",
        json={"mappings": [{"name": "JANE Q SAMPLE", "person_id": me["person_id"]}]},
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["status"] == "imported"
    assert not parked[0].exists()

    paths = PaydarPaths(tmp_path / "home")
    client.post("/api/v1/lock")
    vault = Vault.open(paths)
    vault.unlock(_PASS)
    with vault.read() as conn:
        repos = Repos(conn)
        sha = scan.json()["outcomes"][0]["file_sha256"]
        log = repos.get_ingestion_log(sha)
        assert log is not None
        assert (log.status, log.lifecycle) == ("imported", "deleted")
        assert repos.get_statement_file(sha) is not None


def test_retain_parked_file_stays_after_resolve(tmp_path: Path) -> None:
    client = _client(tmp_path)
    me = client.get("/api/v1/people").json()["people"][0]
    _park(client, ("JANE Q SAMPLE",), last4="4444")
    statement_id = client.get("/api/v1/holder-review").json()["items"][0]["statement_id"]
    resolved = client.post(
        f"/api/v1/holder-review/{statement_id}/resolve",
        json={"mappings": [{"name": "JANE Q SAMPLE", "person_id": me["person_id"]}]},
    )
    assert resolved.status_code == 200
    assert len(list((tmp_path / "home" / "Inbox").rglob("*.pdf"))) == 1
