"""Unit, property, and fixture-manifest tests for paydar.ledger."""

from __future__ import annotations

import csv
import json
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from paydar.ledger.cashflow import summarise
from paydar.ledger.dedupe import (
    assign_occurrence_indexes,
    dedupe_key,
    mask_card_numbers,
    normalize_for_hash,
    normalize_merchant,
)
from paydar.ledger.models import (
    AccountClass,
    AccountType,
    AmountParseError,
    CategorySpend,
    Direction,
    EffectiveLine,
    KindHint,
    ReconRow,
    ReconStatus,
    StatementFacts,
    TransferLine,
    TransferStatus,
    TxStatus,
)
from paydar.ledger.money import format_cents, parse_amount, user_cents
from paydar.ledger.reconcile import reconcile
from paydar.ledger.transfers import (
    classify_direction,
    detect_transfer_pattern,
    match_transfers,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
FIXTURES_DIR = REPO_ROOT / "fixtures"
MANIFEST_PATH = FIXTURES_DIR / "manifest.json"
MANIFEST_STATEMENTS: list[dict[str, Any]] = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))[
    "statements"
]

_OFX_TRN_RE = re.compile(
    r"<STMTTRN>.*?<DTPOSTED>(?P<dt>\d{8})</DTPOSTED>.*?<TRNAMT>(?P<amt>[^<]+)</TRNAMT>.*?</STMTTRN>",
    re.DOTALL,
)


def _load_fixture_rows(stmt: dict[str, Any]) -> tuple[ReconRow, ...]:
    path = FIXTURES_DIR / stmt["path"]
    account_class = AccountClass(stmt["account_class"])
    rows: list[ReconRow] = []

    if stmt["format"] == "csv":
        with path.open(encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                post_dt = datetime.strptime(row["Date"], "%m/%d/%Y").date()
                amt = parse_amount(row["Amount"])
                rows.append(ReconRow(amount_cents=amt, post_date=post_dt))
    elif stmt["format"] == "ofx":
        text = path.read_text(encoding="utf-8")
        for match in _OFX_TRN_RE.finditer(text):
            post_dt = datetime.strptime(match.group("dt"), "%Y%m%d").date()
            raw_amt = parse_amount(match.group("amt"))
            # OFX credit-card TRNAMT is negative for purchases and positive for payments;
            # account perspective for liabilities is positive for purchases, negative for payments.
            amt = -raw_amt if account_class is AccountClass.LIABILITY else raw_amt
            rows.append(ReconRow(amount_cents=amt, post_date=post_dt))
    else:
        raise AssertionError(f"Unsupported fixture format: {stmt['format']}")

    return tuple(rows)


# ---------------------------------------------------------------------------
# money.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("$1,234.56", 123456),
        ("(1,234.56)", -123456),
        ("($1,234.56)", -123456),
        ("-45.2", -4520),
        ("100", 10000),
        ("0", 0),
        ("-0.00", 0),
        (".50", 50),
        ("-.5", -50),
        ("+$12.34", 1234),
        ("$-12.34", -1234),
        ("  -$1,000.05  ", -100005),
    ],
)
def test_parse_amount_valid(raw: str, expected: int) -> None:
    assert parse_amount(raw) == expected


@pytest.mark.parametrize("bad", [123, 12.34, None, ["10"]])
def test_parse_amount_non_str_raises_type_error(bad: Any) -> None:
    with pytest.raises(TypeError):
        parse_amount(bad)


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "abc",
        "$12.345",
        "0.001",
        "1,23.45",
        "12.",
        "()",
        "(-10.00)",
        "+-10.00",
        "-$+10.00",
        "$",
    ],
)
def test_parse_amount_invalid_raises_amount_parse_error(bad: str) -> None:
    with pytest.raises(AmountParseError):
        parse_amount(bad)


@pytest.mark.parametrize(
    ("cents", "expected"),
    [
        (123456, "$1,234.56"),
        (-123456, "-$1,234.56"),
        (0, "$0.00"),
        (5, "$0.05"),
        (-5, "-$0.05"),
        (100, "$1.00"),
        (100000000, "$1,000,000.00"),
    ],
)
def test_format_cents(cents: int, expected: str) -> None:
    assert format_cents(cents) == expected


def test_format_cents_rejects_bool_and_non_int() -> None:
    with pytest.raises(TypeError):
        format_cents(True)
    with pytest.raises(TypeError):
        format_cents("100")  # type: ignore[arg-type]


def test_user_cents_perspective() -> None:
    assert user_cents(AccountClass.ASSET, 5000) == 5000
    assert user_cents(AccountClass.ASSET, -5000) == -5000
    assert user_cents(AccountClass.LIABILITY, 5000) == -5000
    assert user_cents(AccountClass.LIABILITY, -5000) == 5000


@given(cents=st.integers(min_value=-(10**12), max_value=10**12))
def test_money_round_trip_property(cents: int) -> None:
    formatted = format_cents(cents)
    assert parse_amount(formatted) == cents


# ---------------------------------------------------------------------------
# dedupe.py
# ---------------------------------------------------------------------------


def test_mask_card_numbers_luhn_and_labeled() -> None:
    # Luhn-valid 16-digit Visa test number (contiguous & hyphenated)
    assert mask_card_numbers("PAID 4111111111111111 TODAY") == "PAID ••••1111 TODAY"
    assert mask_card_numbers("CARD 4111-1111-1111-1111") == "CARD ••••1111"
    # Luhn-invalid 16-digit number is not masked unless labeled
    assert mask_card_numbers("REF 4111111111111112") == "REF 4111111111111112"
    # Labeled ACCT / CARD / ROUTING numbers are masked
    assert mask_card_numbers("XFER ACCT 000123456789") == "XFER ACCT ••••6789"
    assert mask_card_numbers("ROUTING: 021000021") == "ROUTING: ••••0021"
    assert mask_card_numbers("CARD #98765432") == "CARD #••••5432"


def test_normalize_for_hash_and_merchant() -> None:
    assert normalize_for_hash("  CVS/PHARMACY #9035! ") == "CVS PHARMACY 9035"
    assert normalize_merchant("CVS/PHARMACY #9035") == "CVS PHARMACY"
    assert normalize_merchant("SQ *BLUE BOTTLE COFFEE") == "BLUE BOTTLE COFFEE"
    long_name = "SUPER LONG MERCHANT NAME THAT DEFINITELY EXCEEDS FORTY CHARACTERS"
    result = normalize_merchant(long_name)
    assert len(result) <= 40
    assert not result.endswith(" ")


def test_assign_occurrence_indexes() -> None:
    d = date(2026, 7, 1)
    keys = [
        ("acc1", d, -500, "COFFEE"),
        ("acc1", d, -1200, "LUNCH"),
        ("acc1", d, -500, "COFFEE"),
        ("acc1", d, -500, "COFFEE"),
    ]
    assert assign_occurrence_indexes(keys) == [0, 0, 1, 2]


def test_dedupe_key_prefixes_and_determinism() -> None:
    d_tx = date(2026, 7, 1)
    d_post = date(2026, 7, 2)

    k_fitid = dedupe_key(
        account_id="acc1",
        fitid="FIT-123",
        status=TxStatus.POSTED,
        post_date=d_post,
        tx_date=d_tx,
        amount_cents=-1000,
        norm_desc="TARGET",
        occurrence_index=0,
    )
    assert k_fitid.startswith("fitid:")
    assert len(k_fitid) == len("fitid:") + 64

    k_pend = dedupe_key(
        account_id="acc1",
        fitid="   ",
        status=TxStatus.PENDING,
        post_date=d_post,
        tx_date=d_tx,
        amount_cents=-1000,
        norm_desc="TARGET",
        occurrence_index=0,
    )
    assert k_pend.startswith("pend:")

    k_h1_0 = dedupe_key(
        account_id="acc1",
        fitid=None,
        status=TxStatus.POSTED,
        post_date=d_post,
        tx_date=d_tx,
        amount_cents=-1000,
        norm_desc="TARGET",
        occurrence_index=0,
    )
    k_h1_1 = dedupe_key(
        account_id="acc1",
        fitid=None,
        status=TxStatus.POSTED,
        post_date=d_post,
        tx_date=d_tx,
        amount_cents=-1000,
        norm_desc="TARGET",
        occurrence_index=1,
    )
    assert k_h1_0.startswith("h1:")
    assert k_h1_0 != k_h1_1


# ---------------------------------------------------------------------------
# reconcile.py
# ---------------------------------------------------------------------------


def test_reconcile_pending_when_balances_missing() -> None:
    facts = StatementFacts(
        account_class=AccountClass.ASSET,
        account_type=AccountType.CHECKING,
        opening_cents=None,
        closing_cents=10000,
        rows=(),
    )
    res = reconcile(facts)
    assert res.status is ReconStatus.PENDING
    assert res.delta_cents is None


def test_reconcile_ignores_pending_rows() -> None:
    facts = StatementFacts(
        account_class=AccountClass.ASSET,
        account_type=AccountType.CHECKING,
        opening_cents=10000,
        closing_cents=15000,
        rows=(
            ReconRow(amount_cents=5000, post_date=date(2026, 7, 1), status=TxStatus.POSTED),
            ReconRow(amount_cents=-9999, post_date=date(2026, 7, 2), status=TxStatus.PENDING),
        ),
    )
    res = reconcile(facts)
    assert res.status is ReconStatus.RECONCILED
    assert res.computed_cents == 15000
    assert res.delta_cents == 0


@given(
    opening=st.integers(min_value=-(10**9), max_value=10**9),
    posted_amounts=st.lists(st.integers(min_value=-(10**7), max_value=10**7), max_size=30),
    pending_amounts=st.lists(st.integers(min_value=-(10**7), max_value=10**7), max_size=10),
    injected_delta=st.integers(min_value=-(10**6), max_value=10**6),
    account_class=st.sampled_from([AccountClass.ASSET, AccountClass.LIABILITY]),
)
def test_reconcile_invariant_property(
    opening: int,
    posted_amounts: list[int],
    pending_amounts: list[int],
    injected_delta: int,
    account_class: AccountClass,
) -> None:
    d = date(2026, 7, 15)
    rows = tuple(
        [ReconRow(amount_cents=a, post_date=d, status=TxStatus.POSTED) for a in posted_amounts]
        + [ReconRow(amount_cents=a, post_date=d, status=TxStatus.PENDING) for a in pending_amounts]
    )
    expected_computed = opening + sum(posted_amounts)
    closing = expected_computed + injected_delta
    account_type = (
        AccountType.CHECKING if account_class is AccountClass.ASSET else AccountType.CREDIT_CARD
    )
    facts = StatementFacts(
        account_class=account_class,
        account_type=account_type,
        opening_cents=opening,
        closing_cents=closing,
        rows=rows,
    )
    res = reconcile(facts)
    assert res.computed_cents == expected_computed
    assert res.expected_cents == closing
    assert res.delta_cents == injected_delta
    assert res.status is (ReconStatus.RECONCILED if injected_delta == 0 else ReconStatus.MISMATCH)


@pytest.mark.parametrize(
    "stmt",
    MANIFEST_STATEMENTS,
    ids=[s["path"] for s in MANIFEST_STATEMENTS],
)
def test_reconcile_every_manifest_statement(stmt: dict[str, Any]) -> None:
    rows = _load_fixture_rows(stmt)
    assert len(rows) == stmt["file_row_count"]

    account_class = AccountClass(stmt["account_class"])
    account_type = (
        AccountType.CHECKING if account_class is AccountClass.ASSET else AccountType.CREDIT_CARD
    )
    facts = StatementFacts(
        account_class=account_class,
        account_type=account_type,
        opening_cents=stmt["opening_cents"],
        closing_cents=stmt["closing_cents"],
        rows=rows,
    )
    res = reconcile(facts)
    expected_delta = stmt["expected_delta_cents"]
    assert res.delta_cents == expected_delta
    assert res.expected_cents == stmt["closing_cents"]
    expected_status = ReconStatus.RECONCILED if expected_delta == 0 else ReconStatus.MISMATCH
    assert res.status is expected_status


# ---------------------------------------------------------------------------
# transfers.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("desc", "expected"),
    [
        ("SYNTHCARD AUTOPAY", True),
        ("PAYMENT THANK YOU", True),
        ("ONLINE TRANSFER TO SAVINGS", True),
        ("ACH PAYMENT CHASE", True),
        ("EPAYMENT RECEIVED", True),
        ("CHASE CREDIT CRD EPAY", True),
        ("PARKVIEW APTS RENT ACH", False),
        ("WHOLEFDS MKT #3911 AUSTIN TX", False),
    ],
)
def test_detect_transfer_pattern(desc: str, expected: bool) -> None:
    assert detect_transfer_pattern(desc) is expected


def test_classify_direction() -> None:
    assert (
        classify_direction(
            account_class=AccountClass.ASSET,
            amount_cents=-5000,
            kind_hint=KindHint.PAYMENT,
            is_transfer_candidate=True,
        )
        is Direction.TRANSFER
    )
    assert (
        classify_direction(
            account_class=AccountClass.ASSET,
            amount_cents=250000,
            kind_hint=KindHint.OTHER,
            is_transfer_candidate=False,
        )
        is Direction.INFLOW
    )
    assert (
        classify_direction(
            account_class=AccountClass.ASSET,
            amount_cents=-180000,
            kind_hint=KindHint.PURCHASE,
            is_transfer_candidate=False,
        )
        is Direction.OUTFLOW
    )
    assert (
        classify_direction(
            account_class=AccountClass.LIABILITY,
            amount_cents=4500,
            kind_hint=KindHint.PURCHASE,
            is_transfer_candidate=False,
        )
        is Direction.OUTFLOW
    )
    assert (
        classify_direction(
            account_class=AccountClass.LIABILITY,
            amount_cents=-4500,
            kind_hint=KindHint.REFUND,
            is_transfer_candidate=False,
        )
        is Direction.CONTRA_EXPENSE
    )


def test_match_transfers() -> None:
    lines = [
        TransferLine(
            line_id="ck-1",
            tx_id="t1",
            account_id="checking",
            account_type=AccountType.CHECKING,
            post_date=date(2026, 7, 20),
            user_cents=-71905,
            raw_description="SYNTHCARD AUTOPAY",
            is_candidate=True,
        ),
        TransferLine(
            line_id="cc-1",
            tx_id="t2",
            account_id="card",
            account_type=AccountType.CREDIT_CARD,
            post_date=date(2026, 7, 21),
            user_cents=71905,
            raw_description="PAYMENT THANK YOU",
            is_candidate=True,
        ),
        # Outside max_days window -> stays unmatched
        TransferLine(
            line_id="ck-2",
            tx_id="t3",
            account_id="checking",
            account_type=AccountType.CHECKING,
            post_date=date(2026, 7, 1),
            user_cents=-10000,
            raw_description="ONLINE TRANSFER",
            is_candidate=True,
        ),
        TransferLine(
            line_id="sav-2",
            tx_id="t4",
            account_id="savings",
            account_type=AccountType.SAVINGS,
            post_date=date(2026, 7, 15),
            user_cents=10000,
            raw_description="ONLINE TRANSFER",
            is_candidate=True,
        ),
        # Same account opposite sign -> must not match
        TransferLine(
            line_id="ck-same",
            tx_id="t5",
            account_id="checking",
            account_type=AccountType.CHECKING,
            post_date=date(2026, 7, 2),
            user_cents=10000,
            raw_description="ONLINE TRANSFER",
            is_candidate=True,
        ),
    ]
    res = match_transfers(lines, max_days=5)
    assert res.pairs == (("ck-1", "cc-1"),)
    assert res.unmatched == ("ck-2", "sav-2", "ck-same")


# ---------------------------------------------------------------------------
# cashflow.py
# ---------------------------------------------------------------------------


def test_summarise_cashflow_and_trust_filtering() -> None:
    lines = [
        # Income: +$2,500.00
        EffectiveLine(
            tx_id="t1",
            split_id=None,
            account_class=AccountClass.ASSET,
            status=TxStatus.POSTED,
            tx_date=date(2026, 7, 3),
            post_date=date(2026, 7, 3),
            category_id="salary",
            group_key="income",
            direction=Direction.INFLOW,
            transfer_status=TransferStatus.N_A,
            amount_cents=250000,
        ),
        # Checking rent outflow: -$1,800.00 -> +$1,800.00 spend
        EffectiveLine(
            tx_id="t2",
            split_id=None,
            account_class=AccountClass.ASSET,
            status=TxStatus.POSTED,
            tx_date=date(2026, 7, 1),
            post_date=date(2026, 7, 1),
            category_id="rent",
            group_key="housing",
            direction=Direction.OUTFLOW,
            transfer_status=TransferStatus.N_A,
            amount_cents=-180000,
        ),
        # Credit card purchase: +$100.00 liability -> +$100.00 spend
        EffectiveLine(
            tx_id="t3",
            split_id=None,
            account_class=AccountClass.LIABILITY,
            status=TxStatus.POSTED,
            tx_date=date(2026, 7, 10),
            post_date=date(2026, 7, 12),
            category_id="groceries",
            group_key="food",
            direction=Direction.OUTFLOW,
            transfer_status=TransferStatus.N_A,
            amount_cents=10000,
        ),
        # Credit card refund: -$20.00 liability -> -$20.00 spend
        EffectiveLine(
            tx_id="t4",
            split_id=None,
            account_class=AccountClass.LIABILITY,
            status=TxStatus.POSTED,
            tx_date=date(2026, 7, 15),
            post_date=date(2026, 7, 16),
            category_id="groceries",
            group_key="food",
            direction=Direction.CONTRA_EXPENSE,
            transfer_status=TransferStatus.N_A,
            amount_cents=-2000,
        ),
        # Matched transfer pair (excluded from income & spend)
        EffectiveLine(
            tx_id="t5",
            split_id=None,
            account_class=AccountClass.ASSET,
            status=TxStatus.POSTED,
            tx_date=date(2026, 7, 20),
            post_date=date(2026, 7, 20),
            category_id="transfer",
            group_key="transfer",
            direction=Direction.TRANSFER,
            transfer_status=TransferStatus.MATCHED,
            amount_cents=-50000,
        ),
        EffectiveLine(
            tx_id="t6",
            split_id=None,
            account_class=AccountClass.LIABILITY,
            status=TxStatus.POSTED,
            tx_date=date(2026, 7, 20),
            post_date=date(2026, 7, 20),
            category_id="transfer",
            group_key="transfer",
            direction=Direction.TRANSFER,
            transfer_status=TransferStatus.MATCHED,
            amount_cents=-50000,
        ),
        # Unmatched transfer out: -$300.00
        EffectiveLine(
            tx_id="t7",
            split_id=None,
            account_class=AccountClass.ASSET,
            status=TxStatus.POSTED,
            tx_date=date(2026, 7, 22),
            post_date=date(2026, 7, 22),
            category_id="transfer",
            group_key="transfer",
            direction=Direction.TRANSFER,
            transfer_status=TransferStatus.UNMATCHED,
            amount_cents=-30000,
        ),
        # Untrusted line in window: -$50.00
        EffectiveLine(
            tx_id="t8",
            split_id=None,
            account_class=AccountClass.ASSET,
            status=TxStatus.POSTED,
            tx_date=date(2026, 7, 25),
            post_date=date(2026, 7, 25),
            category_id="dining",
            group_key="food",
            direction=Direction.OUTFLOW,
            transfer_status=TransferStatus.N_A,
            amount_cents=-5000,
            is_trusted=False,
        ),
        # Out-of-window line (tx_date in July, post_date in August)
        EffectiveLine(
            tx_id="t9",
            split_id=None,
            account_class=AccountClass.ASSET,
            status=TxStatus.POSTED,
            tx_date=date(2026, 7, 31),
            post_date=date(2026, 8, 2),
            category_id="dining",
            group_key="food",
            direction=Direction.OUTFLOW,
            transfer_status=TransferStatus.N_A,
            amount_cents=-1500,
        ),
    ]

    summary = summarise(lines, start=date(2026, 7, 1), end=date(2026, 7, 31))
    assert summary.income_cents == 250000
    assert summary.net_spend_cents == 180000 + 10000 - 2000 + 1500
    assert summary.unmatched_transfer_cents == -30000
    assert summary.to_savings_cents == 250000 - 189500
    assert summary.matched_transfer_lines == 2
    assert summary.untrusted_line_count == 1
    assert summary.includes_untrusted is False
    assert summary.by_category == (
        CategorySpend(category_id="rent", group_key="housing", net_spend_cents=180000),
        CategorySpend(category_id="groceries", group_key="food", net_spend_cents=8000),
        CategorySpend(category_id="dining", group_key="food", net_spend_cents=1500),
    )

    # With post_date bucketing (excludes t9 whose post_date is Aug 2) and include_untrusted=True
    summary_post = summarise(
        lines,
        start=date(2026, 7, 1),
        end=date(2026, 7, 31),
        bucketing="post_date",
        include_untrusted=True,
    )
    assert summary_post.net_spend_cents == 180000 + 10000 - 2000 + 5000
    assert summary_post.includes_untrusted is True
    assert summary_post.untrusted_line_count == 1
