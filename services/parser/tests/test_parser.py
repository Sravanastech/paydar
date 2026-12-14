"""Tests for the isolated statement parser (OFX/QFX, CSV profiles, PDF sniffing, worker guards)."""

from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from paydar_contracts.parse import ParseError, ParseResult
from paydar_parser.csv_profiles import Profile, load_profiles, parse_csv
from paydar_parser.ofx import parse_amount_cents, parse_ofx
from paydar_parser.sniff import detect_format, pdf_is_encrypted
from paydar_parser.worker import parse_file

REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURES_DIR = REPO_ROOT / "fixtures"
PROFILES_DIR = REPO_ROOT / "services" / "parser" / "profiles"


def _load_manifest_entries() -> list[dict[str, Any]]:
    data: dict[str, Any] = json.loads((FIXTURES_DIR / "manifest.json").read_text(encoding="utf-8"))
    entries: list[dict[str, Any]] = data["statements"]
    return entries


MANIFEST_ENTRIES = _load_manifest_entries()


@pytest.mark.parametrize(
    "entry",
    MANIFEST_ENTRIES,
    ids=[str(e["path"]) for e in MANIFEST_ENTRIES],
)
def test_manifest_statement_exact_reconciliation(entry: dict[str, Any]) -> None:
    stmt_path = FIXTURES_DIR / str(entry["path"])
    expected_sha = hashlib.sha256(stmt_path.read_bytes()).hexdigest()

    result = parse_file(
        stmt_path,
        job_id=f"job-{entry['path']}",
        expected_sha256=expected_sha,
        profiles_dir=PROFILES_DIR,
    )
    assert isinstance(result, ParseResult), f"Unexpected ParseError: {result}"
    assert result.file_sha256 == expected_sha
    assert result.file_format == entry["format"]
    assert len(result.statements) == 1

    stmt = result.statements[0]
    assert len(stmt.rows) == entry["file_row_count"]
    assert stmt.closing_balance_cents == entry["closing_cents"]

    if entry["format"] == "csv":
        assert stmt.balance_source == "running_balance"
        assert stmt.opening_balance_cents == entry["opening_cents"]
        assert stmt.account_hint.institution_key == entry["institution"]
    else:
        assert stmt.balance_source == "statement"
        assert stmt.opening_balance_cents is None

    row_sum = sum(r.amount_cents for r in stmt.rows)
    opening_cents = int(entry["opening_cents"])
    closing_cents = int(entry["closing_cents"])
    expected_delta = int(entry["expected_delta_cents"])

    assert opening_cents + row_sum + expected_delta == closing_cents


def test_cross_format_ofx_and_csv_match_identically() -> None:
    ofx_res = parse_file(
        FIXTURES_DIR / "synthetic/synthbank/checking/2026-07.ofx",
        job_id="cross-ofx",
        profiles_dir=PROFILES_DIR,
    )
    csv_res = parse_file(
        FIXTURES_DIR / "synthetic/synthbank/checking/2026-07.csv",
        job_id="cross-csv",
        profiles_dir=PROFILES_DIR,
    )
    assert isinstance(ofx_res, ParseResult)
    assert isinstance(csv_res, ParseResult)

    ofx_stmt = ofx_res.statements[0]
    csv_stmt = csv_res.statements[0]
    assert ofx_stmt.closing_balance_cents == csv_stmt.closing_balance_cents
    assert [(r.post_date, r.amount_cents, r.raw_description) for r in ofx_stmt.rows] == [
        (r.post_date, r.amount_cents, r.raw_description) for r in csv_stmt.rows
    ]


def test_parse_sgml_ofx_1x_and_qfx() -> None:
    sgml = (
        b"OFXHEADER:100\n"
        b"DATA:OFXSGML\n"
        b"VERSION:102\n"
        b"\n"
        b"<OFX>\n"
        b"<SIGNONMSGSRSV1><SONRS><FI><ORG>First National\n</FI></SONRS></SIGNONMSGSRSV1>\n"
        b"<BANKMSGSRSV1><STMTTRNRS><STMTRS>\n"
        b"<BANKACCTFROM><ACCTID>999988887777\n<ACCTTYPE>SAVINGS\n</BANKACCTFROM>\n"
        b"<BANKTRANLIST>\n"
        b"<DTSTART>20260601000000[-5:EST]\n"
        b"<DTEND>20260630000000[-5:EST]\n"
        b"<STMTTRN>\n"
        b"<TRNTYPE>INT\n"
        b"<DTPOSTED>20260630120000[-5:EST]\n"
        b"<TRNAMT>12.34\n"
        b"<FITID>INT20260630\n"
        b"<NAME>INTEREST PAID\n"
        b"<MEMO>June APY &amp; Bonus\n"
        b"</STMTTRN>\n"
        b"</BANKTRANLIST>\n"
        b"<LEDGERBAL><BALAMT>1012.34\n</LEDGERBAL>\n"
        b"</STMTRS></STMTTRNRS></BANKMSGSRSV1>\n"
        b"</OFX>\n"
    )
    assert detect_format(sgml, "statement.qfx") == "ofx"
    result = parse_ofx(sgml, job_id="sgml-1", file_sha256="abc", name_hint="statement.qfx")
    assert result.file_format == "qfx"
    stmt = result.statements[0]
    assert stmt.account_hint.institution_key == "first_national"
    assert stmt.account_hint.account_type == "savings"
    assert stmt.account_hint.last4 == "7777"
    assert stmt.period_start == date(2026, 6, 1)
    assert stmt.period_end == date(2026, 6, 30)
    assert stmt.closing_balance_cents == 101234
    assert len(stmt.rows) == 1
    assert stmt.rows[0].amount_cents == 1234
    assert stmt.rows[0].kind_hint == "interest"
    assert stmt.rows[0].raw_description == "INTEREST PAID - June APY & Bonus"
    assert stmt.rows[0].fitid == "INT20260630"


def test_encrypted_and_unencrypted_pdf_detection(tmp_path: Path) -> None:
    encrypted_pdf = (
        b"%PDF-1.7\n1 0 obj << /Type /Catalog >> endobj\n"
        b"trailer << /Root 1 0 R /Encrypt 2 0 R >>\n%%EOF\n"
    )
    plain_pdf = (
        b"%PDF-1.7\n1 0 obj << /Type /Catalog /Encrypted false >> endobj\n"
        b"trailer << /Root 1 0 R >>\n%%EOF\n"
    )
    assert detect_format(encrypted_pdf, "stmt.pdf") == "pdf"
    assert pdf_is_encrypted(encrypted_pdf) is True
    assert pdf_is_encrypted(plain_pdf) is False

    enc_path = tmp_path / "enc.pdf"
    enc_path.write_bytes(encrypted_pdf)
    enc_res = parse_file(enc_path, job_id="pdf-enc")
    assert isinstance(enc_res, ParseError)
    assert enc_res.error_code == "needs_password"

    plain_path = tmp_path / "plain.pdf"
    plain_path.write_bytes(plain_pdf)
    plain_res = parse_file(plain_path, job_id="pdf-plain")
    assert isinstance(plain_res, ParseError)
    assert plain_res.error_code == "no_parser"


def test_worker_security_and_validation_guards(tmp_path: Path) -> None:
    target = tmp_path / "real.csv"
    target.write_text("Date,Description,Amount,Balance\n07/01/2026,COFFEE,-4.50,95.50\n")

    link = tmp_path / "link.csv"
    link.symlink_to(target)
    sym_res = parse_file(link, job_id="sym-1")
    assert isinstance(sym_res, ParseError)
    assert sym_res.error_code == "symlink_refused"

    oversize_res = parse_file(target, job_id="size-1", max_bytes=10)
    assert isinstance(oversize_res, ParseError)
    assert oversize_res.error_code == "oversize"

    bad_hash_res = parse_file(target, job_id="hash-1", expected_sha256="0" * 64)
    assert isinstance(bad_hash_res, ParseError)
    assert bad_hash_res.error_code == "hash_mismatch"

    missing_res = parse_file(tmp_path / "nope.csv", job_id="miss-1")
    assert isinstance(missing_res, ParseError)
    assert missing_res.error_code == "not_found"

    bin_path = tmp_path / "random.bin"
    bin_path.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
    unk_res = parse_file(bin_path, job_id="unk-1")
    assert isinstance(unk_res, ParseError)
    assert unk_res.error_code == "unsupported_type"

    unknown_csv = tmp_path / "weird.csv"
    unknown_csv.write_text("Foo,Bar,Baz\n1,2,3\n")
    no_prof_res = parse_file(unknown_csv, job_id="noprof-1", profiles_dir=PROFILES_DIR)
    assert isinstance(no_prof_res, ParseError)
    assert no_prof_res.error_code == "no_parser"


def test_chase_amex_bofa_and_generic_csv_profiles(tmp_path: Path) -> None:
    chase_csv = tmp_path / "Chase_Activity.csv"
    chase_csv.write_text(
        "Transaction Date,Post Date,Description,Category,Type,Amount,Memo\n"
        "07/20/2026,07/21/2026,PAYMENT THANK YOU,,Payment,500.00,\n"
        "07/15/2026,07/16/2026,WHOLE FOODS MARKET,Groceries,Sale,-84.25,\n",
        encoding="utf-8",
    )
    chase_res = parse_file(chase_csv, job_id="chase-1", profiles_dir=PROFILES_DIR)
    assert isinstance(chase_res, ParseResult)
    assert chase_res.parser_id == "csv:chase_credit_card"
    chase_stmt = chase_res.statements[0]
    assert chase_stmt.account_hint.institution_key == "chase"
    assert chase_stmt.account_hint.account_type == "credit_card"
    assert chase_stmt.balance_source == "none"
    # Reversed from newest_first to chronological oldest_first
    assert chase_stmt.rows[0].tx_date == date(2026, 7, 15)
    assert chase_stmt.rows[0].post_date == date(2026, 7, 16)
    assert chase_stmt.rows[0].amount_cents == 8425  # purchase increases liability
    assert chase_stmt.rows[1].post_date == date(2026, 7, 21)
    assert chase_stmt.rows[1].amount_cents == -50000  # payment reduces liability

    amex_csv = tmp_path / "activity.csv"
    amex_csv.write_text(
        "Date,Description,Amount\n"
        "07/18/2026,AUTOPAY PAYMENT - THANK YOU,-250.00\n"
        "07/10/2026,DELTA AIR LINES,320.50\n",
        encoding="utf-8",
    )
    amex_res = parse_file(amex_csv, job_id="amex-1", profiles_dir=PROFILES_DIR)
    assert isinstance(amex_res, ParseResult)
    assert amex_res.parser_id == "csv:amex_credit_card"
    amex_stmt = amex_res.statements[0]
    assert amex_stmt.rows[0].amount_cents == 32050
    assert amex_stmt.rows[1].amount_cents == -25000

    bofa_csv = tmp_path / "bofa.csv"
    bofa_csv.write_text(
        "Date,Description,Amount,Running Bal.\n"
        '07/01/2026,DIRECT DEPOSIT,"2,000.00","3,500.00"\n'
        '07/02/2026,RENT,-1500.00,"2,000.00"\n',
        encoding="utf-8",
    )
    bofa_res = parse_file(bofa_csv, job_id="bofa-1", profiles_dir=PROFILES_DIR)
    assert isinstance(bofa_res, ParseResult)
    assert bofa_res.parser_id == "csv:bofa_checking"
    bofa_stmt = bofa_res.statements[0]
    assert bofa_stmt.opening_balance_cents == 150000
    assert bofa_stmt.closing_balance_cents == 200000
    assert bofa_stmt.balance_source == "running_balance"

    generic_csv = tmp_path / "my_local_cu.csv"
    generic_csv.write_text(
        "Date,Description,Amount,Balance\n07/01/2026,GROCERY,-50.00,450.00\n",
        encoding="utf-8",
    )
    generic_res = parse_file(generic_csv, job_id="gen-1", profiles_dir=PROFILES_DIR)
    assert isinstance(generic_res, ParseResult)
    assert generic_res.parser_id == "csv:generic_checking"
    assert generic_res.statements[0].opening_balance_cents == 50000
    assert generic_res.statements[0].closing_balance_cents == 45000


def test_split_debit_credit_profile_and_amount_parsing() -> None:
    profile = Profile(
        profile_id="split_bank",
        institution_key="splitbank",
        account_type="checking",
        header_columns=["Date", "Description", "Debit", "Credit"],
        date_column="Date",
        description_column="Description",
        debit_column="Debit",
        credit_column="Credit",
    )
    csv_bytes = (
        b"Date,Description,Debit,Credit\n07/01/2026,COFFEE,4.50,\n07/02/2026,REFUND,,10.00\n"
    )
    res = parse_csv(csv_bytes, profile, job_id="split-1", file_sha256="deadbeef")
    assert [r.amount_cents for r in res.statements[0].rows] == [-450, 1000]

    assert parse_amount_cents("12.34") == 1234
    assert parse_amount_cents("-1,234.56") == -123456
    assert parse_amount_cents("($42.5)") == -4250
    assert parse_amount_cents("100") == 10000
    assert parse_amount_cents("9.9900") == 999
    with pytest.raises(ValueError, match="Sub-cent"):
        parse_amount_cents("1.234")
    with pytest.raises(ValueError, match="Invalid monetary"):
        parse_amount_cents("N/A")

    registry = load_profiles(PROFILES_DIR)
    assert len(registry.profiles) == 6


@pytest.mark.parametrize("tag", ["STMTRS", "CCSTMTRS", "STMTTRN", "NAME"])
def test_ofx_unclosed_tags_parse_in_linear_time(tag: str) -> None:
    """Phase F: lazy DOTALL regexes were quadratic on unclosed tags (64 KB took 1.6 s)."""
    import time  # noqa: PLC0415

    body = b"OFXHEADER:100\n<OFX><STMTRS>" + f"<{tag} ".encode() * 200_000
    started = time.perf_counter()
    try:
        parse_ofx(body, job_id="j", file_sha256="0" * 64)
    except ValueError:
        pass
    # Quadratic parsing took minutes on this input; 3 s tolerates CI and agent CPU contention.
    assert time.perf_counter() - started < 3.0


def _cc_qfx(dtasof: str) -> bytes:
    return (
        b"OFXHEADER:100\nDATA:OFXSGML\nVERSION:102\n\n<OFX>\n"
        b"<SIGNONMSGSRSV1><SONRS><FI><ORG>AMEX\n</FI></SONRS></SIGNONMSGSRSV1>\n"
        b"<CREDITCARDMSGSRSV1><CCSTMTTRNRS><CCSTMTRS>\n"
        b"<CCACCTFROM><ACCTID>XXXXXXXXXXX31005\n</CCACCTFROM>\n"
        b"<BANKTRANLIST>\n<DTSTART>20260701000000\n<DTEND>20260731000000\n"
        b"<STMTTRN>\n<TRNTYPE>DEBIT\n<DTPOSTED>20260710000000\n<TRNAMT>-25.00\n"
        b"<FITID>A1\n<NAME>CAFE\n</STMTTRN>\n</BANKTRANLIST>\n"
        b"<LEDGERBAL><BALAMT>-400.00\n<DTASOF>" + dtasof.encode() + b"\n</LEDGERBAL>\n"
        b"</CCSTMTRS></CCSTMTTRNRS></CREDITCARDMSGSRSV1>\n</OFX>\n"
    )


def test_qfx_ledger_balance_as_of_download_day_is_not_the_statement_closing() -> None:
    later = parse_ofx(_cc_qfx("20261214120000"), job_id="q", file_sha256="x", name_hint="a.qfx")
    assert later.statements[0].closing_balance_cents is None
    assert later.statements[0].balance_source == "none"
    at_end = parse_ofx(_cc_qfx("20260731120000"), job_id="q", file_sha256="y", name_hint="a.qfx")
    assert at_end.statements[0].closing_balance_cents == 40_000


@pytest.mark.parametrize(
    ("dtasof", "trusted"),
    [
        ("20260630120000", False),  # before the period
        ("20260701000000", True),  # first day
        ("20260803235959", True),  # last grace day (end + 3)
        ("20260804000000", False),  # one day past the grace
    ],
)
def test_qfx_ledger_balance_grace_window_edges(dtasof: str, trusted: bool) -> None:
    res = parse_ofx(_cc_qfx(dtasof), job_id="q", file_sha256="z", name_hint="a.qfx")
    assert (res.statements[0].closing_balance_cents is not None) is trusted


def test_qfx_unreadable_ledger_date_keeps_rows_and_drops_only_the_balance() -> None:
    res = parse_ofx(_cc_qfx("N/A"), job_id="q", file_sha256="w", name_hint="a.qfx")
    stmt = res.statements[0]
    assert len(stmt.rows) == 1
    assert stmt.closing_balance_cents is None
