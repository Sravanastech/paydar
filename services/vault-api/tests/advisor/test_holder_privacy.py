"""People in totals and holder-name privacy (Wave 1.2): exclusion, outbound firewall, logs."""

from __future__ import annotations

import hashlib
import io
import logging
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from paydar.advisor.engine import compute_financial_health
from paydar.advisor.planner import compute_net_worth
from paydar.advisor.privacy import build_outbound_payload
from paydar.crypto.envelope import KdfParams
from paydar.ingest.absorb import scan_and_import_inbox
from paydar.ingest.holders import normalize_holder_name
from paydar.ingest.importer import import_parsed, resume_holder_review
from paydar.insights.safe_to_spend import compute_dashboard_insights
from paydar.logs import log_event
from paydar.store.repos import NewPerson, Repos
from paydar.store.vault import Vault
from paydar_contracts.folder import PaydarPaths
from paydar_contracts.parse import AccountHint, FileMeta, ParsedRow, ParsedStatement, ParseResult
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

_PASS = "holder-privacy-passphrase"  # noqa: S105 - test fixture


@pytest.fixture
def home(tmp_path: Path) -> PaydarPaths:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    return paths


@pytest.fixture
def vault(home: PaydarPaths) -> Iterator[Vault]:
    v, _ = Vault.init_new(home, _PASS, kdf=KdfParams.TEST)
    v.unlock(_PASS)
    yield v
    v.lock()


def _person(vault: Vault, name: str, aliases: tuple[str, ...], *, rel: str, include: bool) -> str:
    with vault.write() as conn:
        repos = Repos(conn)
        seeded_self = repos.get_self_person() if rel == "self" else None
        person = seeded_self or repos.create_person(
            NewPerson(display_name=name, relationship=rel, include_in_totals=include)
        )
        for alias in aliases:
            repos.add_person_alias(normalize_holder_name(alias), person.person_id)
        return person.person_id


def _import(vault: Vault, last4: str, names: tuple[str, ...]) -> str:
    stmt = ParsedStatement(
        account_hint=AccountHint(institution_key="chase", account_type="checking", last4=last4),
        period_start=date(2026, 7, 1),
        period_end=date(2026, 7, 31),
        opening_balance_cents=100_000,
        closing_balance_cents=150_000,
        balance_source="statement",
        rows=[
            ParsedRow(
                post_date=date(2026, 7, 5),
                amount_cents=50_000,
                raw_description="ACME CORP PAYROLL",
            )
        ],
        holder_names_hint=names,
    )
    sha = hashlib.sha256(f"privacy-{last4}".encode()).hexdigest()
    now = datetime.now(tz=UTC)
    outcome = import_parsed(
        vault,
        ParseResult(
            job_id=f"job-{last4}",
            file_sha256=sha,
            parser_id="pdf_v1",
            file_format="pdf",
            statements=[stmt],
        ),
        FileMeta(
            file_sha256=sha,
            source_name_hint=f"{last4}.pdf",
            size_bytes=1,
            file_mtime=now,
            detected_at=now,
        ),
        auto_create_account=True,
    )
    return outcome.status


def _account_id(vault: Vault, last4: str) -> str:
    with vault.read() as conn:
        return next(a.account_id for a in Repos(conn).list_accounts() if a.last4 == last4)


def test_excluded_person_accounts_not_in_totals(vault: Vault) -> None:
    _person(vault, "Jane", ("JANE SAMPLE",), rel="self", include=True)
    _person(vault, "Kid", ("KIDDO SAMPLE",), rel="child", include=False)
    assert _import(vault, "1111", ("JANE SAMPLE",)) == "imported"
    assert _import(vault, "2222", ("KIDDO SAMPLE",)) == "imported"
    # Joint with an included person stays in totals.
    assert _import(vault, "3333", ("JANE SAMPLE", "KIDDO SAMPLE")) == "imported"
    kid_acct = _account_id(vault, "2222")

    report = compute_dashboard_insights(vault, period="all")
    assert report.liquid_balance_cents == 300_000
    assert kid_acct not in {b.account_id for b in report.account_balances}
    assert report.income_cents == 100_000

    net = compute_net_worth(vault)
    assert kid_acct not in {a.account_id for a in net.accounts}
    assert net.total_assets_cents == 300_000

    health = compute_financial_health(vault)
    assert health.liquid_balance_cents == 300_000
    assert health.income_cents == 100_000


def test_holder_names_never_in_outbound_payload(vault: Vault) -> None:
    _person(vault, "Jane Sample", ("JANE Q SAMPLE",), rel="self", include=True)
    assert _import(vault, "1111", ("JANE Q SAMPLE",)) == "imported"
    assert _import(vault, "2222", ("MARY SAMPLE",)) == "holder_review"

    payload, check = build_outbound_payload(vault, question="How do I save more?")
    dumped = payload.model_dump_json().upper()
    assert "SAMPLE" not in dumped
    assert "JANE" not in dumped
    assert check.passed is True

    for question in ("Should Jane Q Sample refinance?", "Is mary sample overspending?"):
        _, leak = build_outbound_payload(vault, question=question)
        assert leak.passed is False
        assert "blocklist_term" in {v.rule for v in leak.violations}
        assert all("SAMPLE" not in v.detail.upper() for v in leak.violations)


def _chase_pdf() -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    y = 750
    c.setFont("Helvetica", 10)
    for line in (
        "Chase Total Checking",
        "JANE Q SAMPLE",
        "123 MAIN ST",
        "SPRINGFIELD IL 62701",
        "Account Number: XXXX-4821",
        "Statement Period: 07/01/2026 - 07/31/2026",
        "Opening Balance: $1,500.00",
        "Closing Balance: $1,450.00",
        "07/03/2026 METRO APARTMENTS RENT -$50.00",
    ):
        c.drawString(50, y, line)
        y -= 16
    c.showPage()
    c.save()
    return buf.getvalue()


def test_holder_names_never_logged(
    vault: Vault, home: PaydarPaths, caplog: pytest.LogCaptureFixture
) -> None:
    (home.inbox / "chase_2026_07.pdf").write_bytes(_chase_pdf())
    with caplog.at_level(logging.DEBUG):
        outcomes = scan_and_import_inbox(vault, home, mode="absorb", auto_create_account=True)
        assert [o.status for o in outcomes] == ["holder_review"]
        with vault.read() as conn:
            parked = Repos(conn).list_holder_reviews()
        assert len(parked) == 1
        _person(vault, "Jane", ("JANE Q SAMPLE",), rel="self", include=True)
        assert resume_holder_review(vault, parked[0].statement_id).status == "imported"
        log_event(logging.getLogger("paydar.test"), "probe", holder_names=["JANE Q SAMPLE"])

    assert caplog.records, "expected at least one log record"
    text = "\n".join(r.getMessage() for r in caplog.records).upper()
    assert "SAMPLE" not in text
    assert "JANE" not in text


def test_single_word_person_names_blocked_outbound(vault: Vault) -> None:
    _person(vault, "Priyanka", (), rel="spouse", include=True)
    _person(vault, "Groceries", (), rel="other", include=True)  # equals a category name
    _person(vault, "Income", (), rel="other", include=True)  # a payload key fragment, not a key

    _, leak = build_outbound_payload(vault, question="Can priyanka afford a new car?")
    assert leak.passed is False
    assert "blocklist_term" in {v.rule for v in leak.violations}
    assert all("PRIYANKA" not in v.detail.upper() for v in leak.violations)

    # "Me" (the seeded self person) and category-named people never block a request.
    _, ok = build_outbound_payload(vault, question="How do I save more?")
    assert ok.passed is True
