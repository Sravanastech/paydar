"""End-to-end integration tests for Paydar importer, categorization, insights, CLI, and HTTP API."""

from __future__ import annotations

import base64
import hashlib
import io
import re
import shutil
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from paydar.advisor.local_llm import OllamaClient, OllamaStatus
from paydar.api.cli import main as cli_main
from paydar.api.http import create_app
from paydar.categorize.rules import apply_correction_and_learn, categorize_description
from paydar.crypto.envelope import KdfParams
from paydar.ingest.importer import scan_and_import_inbox
from paydar.insights.safe_to_spend import compute_dashboard_insights
from paydar.store.repos import NewAccount, NewTransaction, Repos
from paydar.store.vault import Vault
from paydar_contracts.folder import PaydarPaths
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

REPO_ROOT = Path(__file__).resolve().parents[4]
SYNTHETIC_DIR = REPO_ROOT / "fixtures" / "synthetic"
PROFILES_DIR = REPO_ROOT / "services" / "parser" / "profiles"


def _copy_clean_synthetic_fixtures(dest_inbox: Path) -> list[Path]:
    copied: list[Path] = []
    for rel in (
        "synthbank/checking/2026-07.ofx",
        "synthbank/checking/2026-08.ofx",
        "synthbank/checking/2026-09.ofx",
        "synthbank/checking/2026-08-15_2026-09-14-overlap.ofx",
        "synthbank/checking/2026-07.csv",
        "synthcard/credit_card/2026-07.ofx",
        "synthcard/credit_card/2026-08.ofx",
        "synthcard/credit_card/2026-09.ofx",
    ):
        src = SYNTHETIC_DIR / rel
        target = dest_inbox / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
        copied.append(target)
    return copied


def test_full_importer_reconcile_dedupe_insights_and_learning(tmp_path: Path) -> None:  # noqa: PLR0915
    """Verify full pipeline on synthetic fixtures: reconciliation, idempotency, insights, learning."""
    paths = PaydarPaths(tmp_path / "paydar_home")
    vault, _recovery_key = Vault.init_new(paths, "test-passphrase-123!", kdf=KdfParams.TEST)
    vault.unlock("test-passphrase-123!")

    try:
        with vault.write() as conn:
            repos = Repos(conn)
            checking = repos.create_account(
                NewAccount(
                    display_label="SynthBank Checking",
                    institution_key="synthbank",
                    account_class="asset",
                    account_type="checking",
                    last4="6789",
                    include_in_sts=True,
                )
            )
            card = repos.create_account(
                NewAccount(
                    display_label="SynthCard Visa",
                    institution_key="synthcard",
                    account_class="liability",
                    account_type="credit_card",
                    last4="1111",
                    include_in_sts=False,
                )
            )

        _copy_clean_synthetic_fixtures(paths.inbox)

        def _categorizer(merchant: str, raw_desc: str) -> tuple[str, str, bool]:
            cat_id, src, needs_review, _ = categorize_description(raw_desc, merchant, ())
            return cat_id, src, needs_review

        outcomes = scan_and_import_inbox(
            vault,
            paths,
            profiles_dir=PROFILES_DIR,
            mode="retain",
            categorizer=_categorizer,
        )
        assert len(outcomes) == 8
        assert all(o.status == "imported" for o in outcomes)

        total_inserted = sum(o.rows_inserted for o in outcomes)
        assert total_inserted > 0

        # Overlap OFX and CSV should have detected duplicates
        total_dups = sum(o.rows_duplicate for o in outcomes)
        assert total_dups > 0

        # Re-importing the same inbox must be 100% idempotent (zero new rows)
        reimport_outcomes = scan_and_import_inbox(
            vault,
            paths,
            profiles_dir=PROFILES_DIR,
            mode="retain",
            categorizer=_categorizer,
        )
        assert reimport_outcomes == []

        with vault.read() as conn:
            repos = Repos(conn)
            stmts = repos.list_statements()
            txs = repos.list_transactions()
            checking_stmts = repos.list_statements(account_id=checking.account_id)
            card_stmts = repos.list_statements(account_id=card.account_id)

        assert len(stmts) == 8
        assert len(txs) == total_inserted
        assert any(s.recon_status == "reconciled" for s in checking_stmts)
        assert any(s.recon_status == "reconciled" for s in card_stmts)
        assert all(s.recon_status != "mismatch" for s in stmts)

        # Transfers between checking autopay and credit card payment should be matched
        matched_transfers = [t for t in txs if t.transfer_status == "matched"]
        assert len(matched_transfers) >= 2

        # Safe-to-Spend insights report
        report = compute_dashboard_insights(vault)
        assert report.liquid_balance_cents > 0
        assert report.safe_to_spend_cents >= 0
        assert report.safe_to_spend_cents <= report.liquid_balance_cents
        assert report.provisional is False
        assert report.income_cents > 0
        assert report.net_spend_cents > 0
        assert len(report.by_category) > 0
        assert len(report.account_balances) == 2
        assert (
            report.breakdown.salary_cents + report.breakdown.other_income_cents
            == report.income_cents
        )
        assert (
            report.breakdown.expenses_cents + report.breakdown.p2p_net_cents
            == report.net_spend_cents
        )
        assert report.breakdown.net_cash_flow_cents == report.income_cents - report.net_spend_cents
        assert report.breakdown.files_count == 8
        assert report.breakdown.transfers_excluded_cents > 0

        # Test rule learning + retroactive recategorization on two uncategorized transactions
        with vault.write() as conn:
            repos = Repos(conn)
            stmt_id = checking_stmts[0].statement_id
            tx1, _ = repos.insert_transaction(
                NewTransaction(
                    account_id=checking.account_id,
                    statement_id=stmt_id,
                    tx_date="2026-09-10",
                    post_date="2026-09-10",
                    raw_description="ACME ROASTERS COFFEE #1",
                    normalized_merchant="ACME ROASTERS COFFEE",
                    amount_cents=-650,
                    dedupe_key="test:acme-roasters-1",
                    direction="outflow",
                    category_id="uncategorized",
                    categorization_source="uncategorized",
                    needs_review=True,
                )
            )
            tx2, _ = repos.insert_transaction(
                NewTransaction(
                    account_id=checking.account_id,
                    statement_id=stmt_id,
                    tx_date="2026-09-12",
                    post_date="2026-09-12",
                    raw_description="ACME ROASTERS COFFEE #2",
                    normalized_merchant="ACME ROASTERS COFFEE",
                    amount_cents=-725,
                    dedupe_key="test:acme-roasters-2",
                    direction="outflow",
                    category_id="uncategorized",
                    categorization_source="uncategorized",
                    needs_review=True,
                )
            )
            assert tx1 is not None and tx2 is not None

        rule_created, retro_count = apply_correction_and_learn(
            vault,
            tx1.tx_id,
            "restaurants_dining",
            create_rule=True,
        )
        assert rule_created is True
        assert retro_count == 1

        with vault.read() as conn:
            repos = Repos(conn)
            updated1 = repos.get_transaction(tx1.tx_id)
            updated2 = repos.get_transaction(tx2.tx_id)
            rules = repos.list_active_rules()

        assert updated1 is not None and updated1.category_id == "restaurants_dining"
        assert updated1.needs_review is False
        assert updated2 is not None and updated2.category_id == "restaurants_dining"
        assert updated2.needs_review is False
        assert len(rules) == 1

        # Verify subsequent categorization uses the learned user rule
        cat_id, src, review, _ = categorize_description(
            "ACME ROASTERS COFFEE #3", "ACME ROASTERS COFFEE", rules
        )
        assert (cat_id, src, review) == ("restaurants_dining", "rule", False)
    finally:
        vault.lock()


def test_absorb_mode_archives_and_routes_needs_attention(tmp_path: Path) -> None:
    """Absorb mode verifies sha256 before unlinking valid files and moves bad files with content-free README."""
    paths = PaydarPaths(tmp_path / "absorb_home")
    vault, _ = Vault.init_new(paths, "absorb-pass-123!", kdf=KdfParams.TEST)
    vault.unlock("absorb-pass-123!")

    try:
        valid_src = SYNTHETIC_DIR / "synthbank/checking/2026-07.ofx"
        valid_dst = paths.inbox / "2026-07.ofx"
        shutil.copy2(valid_src, valid_dst)
        valid_sha = hashlib.sha256(valid_dst.read_bytes()).hexdigest()

        bad_dst = paths.inbox / "mystery.bin"
        bad_dst.write_bytes(b"\x00\x01\x02not-a-statement-12345")

        outcomes = scan_and_import_inbox(
            vault,
            paths,
            profiles_dir=PROFILES_DIR,
            mode="absorb",
            auto_create_accounts=True,
        )
        assert len(outcomes) == 2

        # Valid file was archived in DB and removed from Inbox
        assert not valid_dst.exists()
        with vault.read() as conn:
            archived = Repos(conn).get_statement_file(valid_sha)
        assert archived is not None
        assert hashlib.sha256(archived.content).hexdigest() == valid_sha

        # Bad file was moved to Needs Attention with a digit-free README
        assert not bad_dst.exists()
        moved = paths.needs_attention / "mystery.bin"
        readme = paths.needs_attention / "mystery.bin.README.txt"
        assert moved.exists()
        assert readme.exists()
        readme_text = readme.read_text(encoding="utf-8")
        assert re.search(r"\d", readme_text) is None
    finally:
        vault.lock()


def test_cli_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exercise CLI init, accounts add/list, import, report (redacted & shown), and serve host guard."""
    home = tmp_path / "cli_home"
    monkeypatch.setenv("PAYDAR_PASSPHRASE", "cli-test-secret!")

    assert cli_main(["init", "--home", str(home)]) == 0
    out = capsys.readouterr().out
    assert "Recovery key" in out

    assert (
        cli_main(
            [
                "accounts",
                "add",
                "--home",
                str(home),
                "--institution",
                "synthbank",
                "--type",
                "checking",
                "--last4",
                "6789",
                "--label",
                "Main Checking",
            ]
        )
        == 0
    )
    assert cli_main(["accounts", "list", "--home", str(home)]) == 0
    assert "Main Checking" in capsys.readouterr().out

    paths = PaydarPaths(home)
    shutil.copy2(SYNTHETIC_DIR / "synthbank/checking/2026-07.ofx", paths.inbox / "2026-07.ofx")

    assert (
        cli_main(
            [
                "import",
                "--home",
                str(home),
                "--mode",
                "retain",
                "--profiles-dir",
                str(PROFILES_DIR),
            ]
        )
        == 0
    )
    assert "Processed 1 file(s)" in capsys.readouterr().out

    # Report without --show-amounts redacts dollar figures
    assert cli_main(["report", "--home", str(home)]) == 0
    redacted_out = capsys.readouterr().out
    assert "$***" in redacted_out

    # Report with --show-amounts shows formatted dollars
    assert cli_main(["report", "--home", str(home), "--show-amounts"]) == 0
    full_out = capsys.readouterr().out
    assert "$9,501.03" in full_out

    # Serve refuses non-loopback host
    assert cli_main(["serve", "--home", str(home), "--host", "0.0.0.0"]) == 2  # noqa: S104
    assert "non-loopback" in capsys.readouterr().err


def test_fastapi_http_end_to_end(tmp_path: Path) -> None:  # noqa: PLR0915
    """Exercise the complete FastAPI lifecycle via TestClient."""
    paths = PaydarPaths(tmp_path / "http_home")
    app = create_app(paths, profiles_dir=PROFILES_DIR, kdf=KdfParams.TEST)
    client = TestClient(app, base_url="http://127.0.0.1")

    # 1. Status before init
    r_status = client.get("/api/status")
    assert r_status.status_code == 200
    assert r_status.json() == {"initialized": False, "unlocked": False, "inbox_count": 0}
    assert r_status.headers["cache-control"] == "no-store"
    assert r_status.headers["x-content-type-options"] == "nosniff"
    assert "default-src 'self'" in r_status.headers["content-security-policy"]

    # Dashboard while locked/uninitialized -> 423
    assert client.get("/api/dashboard").status_code == 423

    # 2. Init vault
    r_init = client.post("/api/init", json={"passphrase": "http-vault-pass!"})
    assert r_init.status_code == 200
    init_data = r_init.json()
    assert init_data["initialized"] is True
    assert len(init_data["recovery_key"]) >= 16

    # 3. Unlock (wrong passphrase -> 401, right passphrase -> 200)
    assert client.post("/api/unlock", json={"passphrase": "wrong-pass"}).status_code == 401
    r_unlock = client.post("/api/unlock", json={"passphrase": "http-vault-pass!"})
    assert r_unlock.status_code == 200
    assert r_unlock.json()["unlocked"] is True

    # 4. Create accounts
    r_acct1 = client.post(
        "/api/accounts",
        json={
            "display_label": "SynthBank Checking",
            "institution_key": "synthbank",
            "account_type": "checking",
            "last4": "6789",
        },
    )
    assert r_acct1.status_code == 200
    acct_id = r_acct1.json()["account_id"]

    r_acct2 = client.post(
        "/api/accounts",
        json={
            "display_label": "SynthCard Visa",
            "institution_key": "synthcard",
            "account_type": "credit_card",
            "last4": "1111",
        },
    )
    assert r_acct2.status_code == 200

    # 5. Drop synthetic statements into Inbox and scan
    shutil.copy2(SYNTHETIC_DIR / "synthbank/checking/2026-07.ofx", paths.inbox / "ck-2026-07.ofx")
    shutil.copy2(
        SYNTHETIC_DIR / "synthcard/credit_card/2026-07.ofx", paths.inbox / "cc-2026-07.ofx"
    )

    r_scan = client.post(
        "/api/inbox/scan",
        json={"mode": "retain", "auto_create_accounts": False},
    )
    assert r_scan.status_code == 200
    scan_data = r_scan.json()
    assert scan_data["files_processed"] == 2
    assert scan_data["rows_inserted"] > 0

    # 6. Dashboard reflects imported balances & spending
    r_dash = client.get("/api/dashboard")
    assert r_dash.status_code == 200
    dash = r_dash.json()
    assert dash["active_period"] == "30d"
    assert "30d" in dash["available_periods"]
    assert "all" in dash["available_periods"]
    assert "2026-07" in dash["available_periods"]
    assert dash["liquid_balance_cents"] == 950103
    assert dash["safe_to_spend_cents"] >= 0
    assert dash["income_cents"] == 750000
    assert dash["files_count"] == 2
    cb = dash["cashflow_breakdown"]
    assert cb["salary_cents"] + cb["other_income_cents"] == dash["income_cents"]
    assert cb["expenses_cents"] + cb["p2p_net_cents"] == dash["net_spend_cents"]
    assert cb["net_cash_flow_cents"] == dash["income_cents"] - dash["net_spend_cents"]
    assert cb["transfers_excluded_cents"] >= 0
    assert len(dash["account_balances"]) == 2
    assert len(dash["by_category"]) > 0
    assert len(dash["statements"]) == 2
    assert len(dash["recent_transactions"]) > 0

    r_dash_all = client.get("/api/dashboard?period=all")
    assert r_dash_all.status_code == 200
    assert r_dash_all.json()["active_period"] == "all"

    r_reapply = client.post("/api/rules/reapply")
    assert r_reapply.status_code == 200
    reapply_data = r_reapply.json()
    assert "scanned" in reapply_data
    assert "updated" in reapply_data

    # Seed one uncategorized transaction via a small valid OFX file
    unknown_ofx = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><CURDEF>USD</CURDEF>"
        "<BANKACCTFROM><ACCTID>000123456789</ACCTID><ACCTTYPE>CHECKING</ACCTTYPE></BANKACCTFROM>"
        "<BANKTRANLIST><DTSTART>20260729</DTSTART><DTEND>20260731</DTEND>"
        "<STMTTRN><TRNTYPE>DEBIT</TRNTYPE><DTPOSTED>20260729</DTPOSTED>"
        "<TRNAMT>-42.50</TRNAMT><FITID>CK-UNKNOWN-001</FITID>"
        "<NAME>MYSTERY ARTISAN WORKSHOP</NAME></STMTTRN>"
        "</BANKTRANLIST></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>\n"
    )
    (paths.inbox / "unknown_merchant.ofx").write_text(unknown_ofx, encoding="utf-8")
    r_scan2 = client.post(
        "/api/inbox/scan",
        json={"mode": "retain", "auto_create_accounts": False},
    )
    assert r_scan2.status_code == 200
    assert r_scan2.json()["rows_inserted"] == 1

    # 7. Review queue & categorize
    r_review = client.get("/api/review")
    assert r_review.status_code == 200
    review_data = r_review.json()
    assert review_data["count"] >= 1
    target_tx_id = review_data["items"][0]["tx_id"]

    r_cat = client.post(
        f"/api/review/{target_tx_id}/categorize",
        json={"category_id": "shopping_lifestyle", "create_rule": True},
    )
    assert r_cat.status_code == 200
    assert r_cat.json()["category_id"] == "shopping_lifestyle"
    assert r_cat.json()["rule_created"] is True

    # Review queue no longer contains that transaction
    r_review_after = client.get("/api/review")
    assert all(item["tx_id"] != target_tx_id for item in r_review_after.json()["items"])

    # 8. Lock vault -> /api/dashboard returns 423
    r_lock = client.post("/api/lock")
    assert r_lock.status_code == 200
    assert r_lock.json()["unlocked"] is False
    assert client.get("/api/dashboard").status_code == 423
    assert client.get("/api/review").status_code == 423
    assert client.post("/api/rules/reapply").status_code == 423
    _ = acct_id


def _build_pdf_bytes(lines: list[str]) -> bytes:
    """Render lines of text onto a single-page PDF via reportlab."""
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


def test_pdf_upload_scan_and_advisor_privacy_gate(tmp_path: Path) -> None:  # noqa: PLR0915
    """Upload a real PDF statement, scan/reconcile it, check offline advisor, and verify privacy gate + audit chain."""
    paths = PaydarPaths(tmp_path / "pdf_advisor_home")
    app = create_app(paths, profiles_dir=PROFILES_DIR, kdf=KdfParams.TEST)
    client = TestClient(app, base_url="http://127.0.0.1")

    # Locked vault rejects all 4 new endpoints with 423
    assert client.get("/api/advisor/health").status_code == 423
    assert (
        client.post(
            "/api/inbox/upload",
            json={"filename": "stmt.pdf", "content_b64": base64.b64encode(b"x").decode()},
        ).status_code
        == 423
    )
    assert client.post("/api/advisor/preview", json={"question": "test"}).status_code == 423
    assert client.post("/api/advisor/approve", json={"payload_sha256": "0" * 64}).status_code == 423

    # Init & unlock
    assert client.post("/api/init", json={"passphrase": "pdf-vault-pass!"}).status_code == 200
    assert client.post("/api/unlock", json={"passphrase": "pdf-vault-pass!"}).status_code == 200

    # Reject path traversal and unsupported extensions
    assert (
        client.post(
            "/api/inbox/upload",
            json={"filename": "../evil.pdf", "content_b64": base64.b64encode(b"pdf").decode()},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/inbox/upload",
            json={"filename": "malware.exe", "content_b64": base64.b64encode(b"exe").decode()},
        ).status_code
        == 400
    )

    # Generate a real bank statement PDF with reportlab
    pdf_bytes = _build_pdf_bytes(
        [
            "SynthBank Checking Statement",
            "Account Number: XXXX-4821",
            "Statement Period: 07/01/2026 - 07/31/2026",
            "Opening Balance: $1,500.00",
            "Closing Balance: $2,360.25",
            "Date Description Amount",
            "07/01/2026 ACME CORP DIRECT DEPOSIT $2,500.00",
            "07/03/2026 METRO APARTMENTS RENT -$1,450.00",
            "07/12/2026 WHOLE FOODS MARKET ($124.75)",
            "07/19/2026 STARBUCKS COFFEE -$15.00",
            "07/25/2026 LATE FEE -$50.00",
            "Page 1 of 1",
        ]
    )

    r_upload = client.post(
        "/api/inbox/upload",
        json={
            "filename": "synthbank_2026_07.pdf",
            "content_b64": base64.b64encode(pdf_bytes).decode("ascii"),
        },
    )
    assert r_upload.status_code == 200
    upload_data = r_upload.json()
    assert upload_data["saved_name"] == "synthbank_2026_07.pdf"
    assert upload_data["size_bytes"] == len(pdf_bytes)
    assert upload_data["inbox_count"] == 1

    # Scan inbox and verify reconciled dashboard balance
    r_scan = client.post(
        "/api/inbox/scan",
        json={"mode": "retain", "auto_create_accounts": True},
    )
    assert r_scan.status_code == 200
    scan_data = r_scan.json()
    assert scan_data["files_processed"] == 1
    assert scan_data["rows_inserted"] == 5

    r_dash = client.get("/api/dashboard")
    assert r_dash.status_code == 200
    dash = r_dash.json()
    assert dash["liquid_balance_cents"] == 236025
    assert dash["provisional"] is False

    # Offline advisor health report
    r_health = client.get("/api/advisor/health")
    assert r_health.status_code == 200
    health = r_health.json()
    assert health["as_of"] == "2026-07-31"
    assert 0 <= health["health_score"] <= 100
    assert health["income_cents"] == 250000
    assert health["liquid_balance_cents"] == 236025
    assert health["fees_interest_cents"] >= 0
    assert isinstance(health["needs_pct"], int)
    assert isinstance(health["wants_pct"], int)
    assert isinstance(health["savings_pct"], int)
    assert isinstance(health["debt_pct"], int)
    assert len(health["recommendations"]) >= 1
    assert len(health["tier1_research_topics"]) >= 2

    # Privacy firewall preview: SSN + blocklist term must be blocked
    r_blocked = client.post(
        "/api/advisor/preview",
        json={
            "question": "My SSN is 123-45-6789 and I work at Acme Corp.",
            "mode": "bucket_100_usd",
            "blocklist_terms": ["Acme Corp"],
        },
    )
    assert r_blocked.status_code == 200
    blocked_data = r_blocked.json()
    assert blocked_data["passed"] is False
    violation_rules = {v["rule"] for v in blocked_data["violations"]}
    assert "ssn_pattern" in violation_rules
    assert "blocklist_term" in violation_rules

    # Privacy firewall preview: clean question passes
    r_clean = client.post(
        "/api/advisor/preview",
        json={
            "question": "How can I build a 3 month emergency fund faster?",
            "mode": "bucket_100_usd",
            "blocklist_terms": ["Acme Corp"],
        },
    )
    assert r_clean.status_code == 200
    clean_data = r_clean.json()
    assert clean_data["passed"] is True
    assert clean_data["violations"] == []
    assert clean_data["payload"]["schema_version"] == "v1"
    clean_sha = clean_data["payload_sha256"]
    assert len(clean_sha) == 64

    # Approve outbound payload
    r_approve = client.post("/api/advisor/approve", json={"payload_sha256": clean_sha})
    assert r_approve.status_code == 200
    assert r_approve.json() == {"approved": True, "payload_sha256": clean_sha}

    # Lock via API and verify audit hash chain + zero question leakage in audit_events
    assert client.post("/api/lock").status_code == 200
    vault = Vault.open(paths)
    vault.unlock("pdf-vault-pass!")
    try:
        assert vault.verify_chain() == (True, None)
        with vault.read() as conn:
            audit_rows = conn.execute(
                "SELECT event_type, payload_json FROM audit_events ORDER BY seq ASC"
            ).fetchall()
        event_types = [str(r["event_type"]) for r in audit_rows]
        assert "outbound_blocked" in event_types
        assert "outbound_preview" in event_types
        assert "outbound_approved" in event_types
        all_payloads = " ".join(str(r["payload_json"]) for r in audit_rows)
        assert "123-45-6789" not in all_payloads
        assert "Acme Corp" not in all_payloads
        assert "emergency fund" not in all_payloads
    finally:
        vault.lock()


def test_advisor_pro_endpoints_and_backup_api(tmp_path: Path) -> None:  # noqa: PLR0915
    """Exercise Advisor Pro endpoints (net worth, subscriptions, budgets, debt plan, ask) and Ops API (backup, doctor)."""
    paths = PaydarPaths(tmp_path / "advisor_pro_home")
    app = create_app(paths, profiles_dir=PROFILES_DIR, kdf=KdfParams.TEST)
    client = TestClient(app, base_url="http://127.0.0.1")

    # /api/ops/doctor works even before init/unlock; unlocked-only endpoints return 423
    r_doc_locked = client.get("/api/ops/doctor")
    assert r_doc_locked.status_code == 200
    doc_locked = r_doc_locked.json()
    assert isinstance(doc_locked["ok"], bool)
    assert len(doc_locked["checks"]) >= 4

    assert client.get("/api/advisor/net-worth").status_code == 423
    assert client.get("/api/advisor/subscriptions").status_code == 423
    assert client.get("/api/budgets").status_code == 423
    assert (
        client.post(
            "/api/budgets",
            json={"category_id": "groceries", "limit_cents": 50000, "period_kind": "month"},
        ).status_code
        == 423
    )
    assert (
        client.post(
            "/api/advisor/debt-plan",
            json={"debts": [], "extra_monthly_cents": 0},
        ).status_code
        == 423
    )
    assert (
        client.post("/api/advisor/ask", json={"question": "What is my net worth?"}).status_code
        == 423
    )
    assert client.post("/api/ops/backup").status_code == 423

    # Init, unlock, create accounts, and import synthetic fixtures
    assert client.post("/api/init", json={"passphrase": "pro-vault-pass!"}).status_code == 200
    assert client.post("/api/unlock", json={"passphrase": "pro-vault-pass!"}).status_code == 200

    assert (
        client.post(
            "/api/accounts",
            json={
                "display_label": "SynthBank Checking",
                "institution_key": "synthbank",
                "account_type": "checking",
                "last4": "6789",
            },
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/accounts",
            json={
                "display_label": "SynthCard Visa",
                "institution_key": "synthcard",
                "account_type": "credit_card",
                "last4": "1111",
            },
        ).status_code
        == 200
    )

    _copy_clean_synthetic_fixtures(paths.inbox)
    r_scan = client.post(
        "/api/inbox/scan",
        json={"mode": "retain", "auto_create_accounts": False},
    )
    assert r_scan.status_code == 200
    assert r_scan.json()["rows_inserted"] > 0

    # 1. Net worth
    r_nw = client.get("/api/advisor/net-worth")
    assert r_nw.status_code == 200
    nw = r_nw.json()
    assert nw["total_assets_cents"] > 0
    assert nw["total_liabilities_cents"] >= 0
    assert nw["net_worth_cents"] == nw["total_assets_cents"] - nw["total_liabilities_cents"]
    assert len(nw["accounts"]) == 2
    assert isinstance(nw["as_of"], str) and len(nw["as_of"]) == 10

    # 2. Subscriptions audit
    r_subs = client.get("/api/advisor/subscriptions")
    assert r_subs.status_code == 200
    subs = r_subs.json()
    assert subs["total_monthly_cents"] >= 0
    assert subs["total_annual_cents"] >= 0
    assert subs["price_hike_count"] >= 0
    assert isinstance(subs["items"], list)
    assert len(subs["items"]) >= 1

    # 3. Budgets upsert & report
    r_b_post = client.post(
        "/api/budgets",
        json={"category_id": "groceries", "limit_cents": 50000, "period_kind": "month"},
    )
    assert r_b_post.status_code == 200
    assert r_b_post.json() == {"ok": True, "category_id": "groceries", "limit_cents": 50000}

    r_b_get = client.get("/api/budgets?period=30d")
    assert r_b_get.status_code == 200
    b_data = r_b_get.json()
    assert b_data["period"] == "30d"
    assert len(b_data["items"]) == 1
    assert b_data["items"][0]["category_id"] == "groceries"
    assert b_data["items"][0]["limit_cents"] == 50000
    assert b_data["items"][0]["status"] in {"ok", "warning", "exceeded"}

    # 4. Debt payoff planner (Avalanche vs Snowball)
    r_debt = client.post(
        "/api/advisor/debt-plan",
        json={
            "debts": [
                {
                    "name": "High APR Card",
                    "balance_cents": 400_000,
                    "apr_bps": 2400,
                    "min_payment_cents": 12_000,
                },
                {
                    "name": "Small Store Card",
                    "balance_cents": 150_000,
                    "apr_bps": 1200,
                    "min_payment_cents": 5_000,
                },
            ],
            "extra_monthly_cents": 20_000,
        },
    )
    assert r_debt.status_code == 200
    debt = r_debt.json()
    assert debt["avalanche"]["strategy"] == "avalanche"
    assert debt["snowball"]["strategy"] == "snowball"
    assert debt["avalanche"]["months_to_payoff"] > 0
    assert debt["interest_saved_by_avalanche_cents"] >= 0
    assert debt["months_saved_by_avalanche"] >= 0

    # 5. Offline grounded Q&A
    r_ask = client.post("/api/advisor/ask", json={"question": "What is my net worth?"})
    assert r_ask.status_code == 200
    ask = r_ask.json()
    assert ask["offline"] is True
    assert "net worth" in ask["answer"].lower()
    assert len(ask["facts_used"]) >= 3

    # 6. Encrypted backup creation
    r_bak = client.post("/api/ops/backup")
    assert r_bak.status_code == 200
    bak = r_bak.json()
    backup_dir = Path(bak["backup_dir"])
    assert backup_dir.is_dir()
    assert (backup_dir / "manifest.json").is_file()
    assert len(bak["manifest"]["db_sha256"]) == 64
    assert len(bak["manifest"]["keyfile_sha256"]) == 64

    # 7. Doctor when unlocked
    r_doc = client.get("/api/ops/doctor")
    assert r_doc.status_code == 200
    doc = r_doc.json()
    assert isinstance(doc["ok"], bool)
    check_names = {c["name"] for c in doc["checks"]}
    assert {"synced_folder", "folder_permissions", "vault_files", "no_plaintext_db"} <= check_names


def test_manual_balances_payroll_and_net_worth_api(tmp_path: Path) -> None:  # noqa: PLR0915
    """Exercise manual balances, payroll profile, net worth, and true savings rate APIs to the exact cent."""
    paths = PaydarPaths(tmp_path / "cfp_advisor_home")
    app = create_app(paths, profiles_dir=PROFILES_DIR, kdf=KdfParams.TEST)
    client = TestClient(app, base_url="http://127.0.0.1")

    # All 5 new endpoints return 423 when vault is locked
    assert client.get("/api/advisor/manual-balances").status_code == 423
    assert (
        client.post(
            "/api/advisor/manual-balances",
            json={
                "label": "401(k)",
                "item_class": "asset",
                "item_type": "401k",
                "balance_cents": 100_000,
            },
        ).status_code
        == 423
    )
    assert client.delete("/api/advisor/manual-balances/missing-id").status_code == 423
    assert client.get("/api/advisor/payroll").status_code == 423
    assert (
        client.post(
            "/api/advisor/payroll",
            json={"gross_pay_cents": 500_000, "cadence": "biweekly"},
        ).status_code
        == 423
    )

    # Init, unlock, create checking account, and import one synthetic statement
    assert client.post("/api/init", json={"passphrase": "cfp-vault-pass!"}).status_code == 200
    assert client.post("/api/unlock", json={"passphrase": "cfp-vault-pass!"}).status_code == 200
    assert (
        client.post(
            "/api/accounts",
            json={
                "display_label": "SynthBank Checking",
                "institution_key": "synthbank",
                "account_type": "checking",
                "last4": "6789",
            },
        ).status_code
        == 200
    )
    shutil.copy2(SYNTHETIC_DIR / "synthbank/checking/2026-07.ofx", paths.inbox / "ck-2026-07.ofx")
    r_scan = client.post(
        "/api/inbox/scan",
        json={"mode": "retain", "auto_create_accounts": False},
    )
    assert r_scan.status_code == 200
    assert r_scan.json()["rows_inserted"] > 0

    # Baseline net worth & health before manual items or payroll
    r_nw0 = client.get("/api/advisor/net-worth")
    assert r_nw0.status_code == 200
    nw0 = r_nw0.json()
    base_assets = nw0["total_assets_cents"]
    base_liabilities = nw0["total_liabilities_cents"]
    assert base_assets == 950103
    assert base_liabilities == 0
    assert nw0["net_worth_cents"] == 950103

    r_h0 = client.get("/api/advisor/health")
    assert r_h0.status_code == 200
    h0 = r_h0.json()
    assert h0["pretax_savings_monthly_cents"] == 0
    assert h0["true_savings_rate_pct"] is None

    # Empty manual balances & payroll profile
    assert client.get("/api/advisor/manual-balances").json() == {"items": []}
    assert client.get("/api/advisor/payroll").json() == {"profile": None}

    # POST manual asset + manual liability
    r_asset = client.post(
        "/api/advisor/manual-balances",
        json={
            "label": "Employer 401(k)",
            "item_class": "asset",
            "item_type": "401k",
            "balance_cents": 12_500_000,
        },
    )
    assert r_asset.status_code == 200
    asset_row = r_asset.json()
    assert asset_row["label"] == "Employer 401(k)"
    assert asset_row["balance_cents"] == 12_500_000

    r_loan = client.post(
        "/api/advisor/manual-balances",
        json={
            "label": "Auto Loan",
            "item_class": "liability",
            "item_type": "auto_loan",
            "balance_cents": 1_800_000,
            "apr_bps": 650,
            "min_payment_cents": 42_500,
        },
    )
    assert r_loan.status_code == 200
    loan_row = r_loan.json()
    assert loan_row["apr_bps"] == 650
    assert loan_row["min_payment_cents"] == 42_500

    # GET manual balances lists both
    r_mb = client.get("/api/advisor/manual-balances")
    assert r_mb.status_code == 200
    assert len(r_mb.json()["items"]) == 2

    # Net worth reflects manual asset & liability to the exact cent
    r_nw1 = client.get("/api/advisor/net-worth")
    assert r_nw1.status_code == 200
    nw1 = r_nw1.json()
    assert nw1["total_assets_cents"] == base_assets + 12_500_000
    assert nw1["total_liabilities_cents"] == base_liabilities + 1_800_000
    assert nw1["net_worth_cents"] == (base_assets + 12_500_000) - (base_liabilities + 1_800_000)

    # DELETE manual liability -> 200, second delete -> 404, net worth updates to exact cent
    r_del = client.delete(f"/api/advisor/manual-balances/{loan_row['item_id']}")
    assert r_del.status_code == 200
    assert r_del.json() == {"deleted": True, "item_id": loan_row["item_id"]}
    assert client.delete(f"/api/advisor/manual-balances/{loan_row['item_id']}").status_code == 404

    r_nw2 = client.get("/api/advisor/net-worth")
    assert r_nw2.status_code == 200
    nw2 = r_nw2.json()
    assert nw2["total_assets_cents"] == base_assets + 12_500_000
    assert nw2["total_liabilities_cents"] == base_liabilities
    assert nw2["net_worth_cents"] == base_assets + 12_500_000

    # POST / GET payroll profile & verify /api/advisor/health true_savings_rate_pct to the exact cent
    r_pay_post = client.post(
        "/api/advisor/payroll",
        json={
            "gross_pay_cents": 500_000,
            "pre_tax_401k_cents": 75_000,
            "pre_tax_hsa_cents": 15_000,
            "cadence": "biweekly",
        },
    )
    assert r_pay_post.status_code == 200
    pay_saved = r_pay_post.json()
    assert pay_saved["gross_pay_cents"] == 500_000
    assert pay_saved["pre_tax_401k_cents"] == 75_000
    assert pay_saved["pre_tax_hsa_cents"] == 15_000
    assert pay_saved["cadence"] == "biweekly"

    r_pay_get = client.get("/api/advisor/payroll")
    assert r_pay_get.status_code == 200
    assert r_pay_get.json()["profile"]["gross_pay_cents"] == 500_000

    expected_pretax_monthly = ((75_000 + 15_000) * 26) // 12  # 195_000
    expected_gross_monthly = (500_000 * 26) // 12  # 1_083_333
    r_h1 = client.get("/api/advisor/health")
    assert r_h1.status_code == 200
    h1 = r_h1.json()
    assert h1["pretax_savings_monthly_cents"] == expected_pretax_monthly
    expected_post_tax_savings = max(0, h1["savings_cents"])
    expected_true_rate = ((expected_post_tax_savings + expected_pretax_monthly) * 100) // max(
        1, expected_gross_monthly
    )
    assert h1["true_savings_rate_pct"] == expected_true_rate

    # Verify audit events & hash chain integrity
    assert client.post("/api/lock").status_code == 200
    vault = Vault.open(paths)
    vault.unlock("cfp-vault-pass!")
    try:
        assert vault.verify_chain() == (True, None)
        with vault.read() as conn:
            events = [
                str(r["event_type"])
                for r in conn.execute("SELECT event_type FROM audit_events").fetchall()
            ]
        assert "manual_balance_saved" in events
        assert "manual_balance_deleted" in events
        assert "payroll_profile_saved" in events
    finally:
        vault.lock()


def test_transactions_tab_export_and_ask_paydar_api(  # noqa: PLR0915
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise Transactions search/edit/export, Ollama status, and grounded Ask Paydar HTTP endpoints."""
    paths = PaydarPaths(tmp_path / "tx_tab_home")
    app = create_app(paths, profiles_dir=PROFILES_DIR, kdf=KdfParams.TEST)
    client = TestClient(app, base_url="http://127.0.0.1")

    # All 4 new endpoints return 423 while vault is locked
    assert client.get("/api/transactions").status_code == 423
    assert client.patch("/api/transactions/missing-id", json={"note": "hi"}).status_code == 423
    assert client.post("/api/transactions/export", json={}).status_code == 423
    assert client.get("/api/advisor/ollama-status").status_code == 423

    # Init, unlock, create accounts, and import synthetic statements
    assert client.post("/api/init", json={"passphrase": "tx-tab-pass!"}).status_code == 200
    assert client.post("/api/unlock", json={"passphrase": "tx-tab-pass!"}).status_code == 200
    assert (
        client.post(
            "/api/accounts",
            json={
                "display_label": "SynthBank Checking",
                "institution_key": "synthbank",
                "account_type": "checking",
                "last4": "6789",
            },
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/accounts",
            json={
                "display_label": "SynthCard Visa",
                "institution_key": "synthcard",
                "account_type": "credit_card",
                "last4": "1111",
            },
        ).status_code
        == 200
    )
    shutil.copy2(SYNTHETIC_DIR / "synthbank/checking/2026-07.ofx", paths.inbox / "ck-2026-07.ofx")
    shutil.copy2(
        SYNTHETIC_DIR / "synthcard/credit_card/2026-07.ofx", paths.inbox / "cc-2026-07.ofx"
    )
    r_scan = client.post(
        "/api/inbox/scan",
        json={"mode": "retain", "auto_create_accounts": False},
    )
    assert r_scan.status_code == 200
    assert r_scan.json()["rows_inserted"] > 0

    # 1. GET /api/transactions (full + search query)
    r_all = client.get("/api/transactions")
    assert r_all.status_code == 200
    all_data = r_all.json()
    assert all_data["total_count"] > 0
    assert len(all_data["items"]) == all_data["total_count"]
    assert isinstance(all_data["filtered_net_cents"], int)

    target_tx = all_data["items"][0]
    tx_id = target_tx["tx_id"]
    search_term = target_tx["normalized_merchant"] or target_tx["raw_description"]
    r_search = client.get("/api/transactions", params={"q": search_term})
    assert r_search.status_code == 200
    assert any(item["tx_id"] == tx_id for item in r_search.json()["items"])

    # 2. PATCH /api/transactions/{tx_id} + error codes
    r_patch = client.patch(
        f"/api/transactions/{tx_id}",
        json={
            "category_id": "groceries",
            "note": "Client reimbursable receipt",
            "is_reimbursable": True,
            "create_rule": False,
        },
    )
    assert r_patch.status_code == 200
    patched = r_patch.json()
    assert patched["transaction"]["tx_id"] == tx_id
    assert patched["transaction"]["category_id"] == "groceries"
    assert patched["transaction"]["note"] == "Client reimbursable receipt"
    assert patched["transaction"]["is_reimbursable"] is True
    assert patched["rule_id"] is None
    assert patched["retroactive_count"] == 0

    assert client.patch("/api/transactions/does-not-exist", json={"note": "x"}).status_code == 404
    assert (
        client.patch(
            f"/api/transactions/{tx_id}",
            json={"category_id": "nonexistent_category"},
        ).status_code
        == 400
    )

    # Search by updated note finds the transaction
    r_by_note = client.get("/api/transactions", params={"q": "reimbursable receipt"})
    assert r_by_note.status_code == 200
    assert [item["tx_id"] for item in r_by_note.json()["items"]] == [tx_id]

    # 3. POST /api/transactions/export writes 0600 CSV inside paths.exports
    r_export = client.post("/api/transactions/export", json={"q": "reimbursable receipt"})
    assert r_export.status_code == 200
    exp = r_export.json()
    assert exp["row_count"] == 1
    assert exp["filename"].endswith(".csv")
    export_path = Path(exp["export_path"])
    assert export_path.is_file()
    assert export_path.resolve().parent == paths.exports.resolve()
    assert stat.S_IMODE(export_path.stat().st_mode) == 0o600

    # 4. GET /api/advisor/ollama-status (mocked offline so pytest-socket stays zero-network)
    monkeypatch.setattr(
        OllamaClient,
        "check_status",
        lambda _self: OllamaStatus(
            available=False,
            model="gemma4:e4b-it-qat",
            installed_models=(),
            model_installed=False,
            error="offline",
        ),
    )
    r_ollama = client.get("/api/advisor/ollama-status")
    assert r_ollama.status_code == 200
    ollama_data = r_ollama.json()
    assert ollama_data == {
        "available": False,
        "model": "gemma4:e4b-it-qat",
        "installed_models": [],
        "model_installed": False,
        "error": "offline",
    }

    # 5. POST /api/advisor/ask with use_ollama=False -> deterministic & grounded
    r_ask = client.post(
        "/api/advisor/ask",
        json={"question": "What is my net worth?", "use_ollama": False},
    )
    assert r_ask.status_code == 200
    ask = r_ask.json()
    assert ask["engine"] == "deterministic"
    assert ask["grounded"] is True
    assert ask["offline"] is True
    assert ask["ungrounded_numbers"] == []
    assert ask["fallback_reason"] is None
    assert len(ask["facts_used"]) >= 3
