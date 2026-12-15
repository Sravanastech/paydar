"""ADR-01 zero-trust outbound privacy firewall for Paydar advisor payloads."""

from __future__ import annotations

import calendar
import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal, get_args

from paydar_contracts.categories import CATEGORY_GROUP_BY_ID, LEAF_IDS, GroupKey
from pydantic import BaseModel, ConfigDict, Field, field_validator

from paydar.advisor.engine import compute_financial_health
from paydar.ledger.models import AccountClass
from paydar.ledger.money import user_cents
from paydar.store.people import excluded_account_ids, holder_name_terms
from paydar.store.repos import Repos
from paydar.store.vault import Vault

CoarsenMode = Literal["bucket_100_usd", "bucket_25_usd"]

_SUPPRESS_THRESHOLD_CENTS = 10_000
_MIN_CATEGORY_TX_COUNT = 3
_BUCKET_100_CENTS = 10_000
_BUCKET_25_CENTS = 2_500
_CENTS_PER_USD = 100
_LUHN_MIN_DIGITS = 13
_LUHN_MAX_DIGITS = 19
_LUHN_DOUBLE_THRESHOLD = 9

_DATE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:19|20)\d{2}[-/]\d{1,2}(?:[-/]\d{1,2})?\b"),
    re.compile(r"\b\d{1,2}[-/]\d{1,2}[-/](?:19|20)\d{2}\b"),
    re.compile(r"\b(?:19|20)\d{2}\b"),
    re.compile(
        r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
        r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b",
        re.IGNORECASE,
    ),
)

_RE_SEVEN_PLUS_DIGITS = re.compile(r"\d{7,}")
_RE_LUHN_CANDIDATE = re.compile(r"(?<!\d)(?:\d[\s-]?){12,18}\d(?!\d)")
_RE_SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_RE_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_RE_US_PHONE = re.compile(r"\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}")

_PROMPT_INJECTION_MARKERS: tuple[str, ...] = (
    "ignore previous",
    "ignore all previous",
    "system prompt",
    "new rule:",
)


def coarsen_cents(cents: int, mode: CoarsenMode = "bucket_100_usd") -> int:
    """Round exact integer cents to nearest $100 or $25 USD; suppress |cents| < $100."""
    if abs(cents) < _SUPPRESS_THRESHOLD_CENTS:
        return 0
    step_cents = _BUCKET_100_CENTS if mode == "bucket_100_usd" else _BUCKET_25_CENTS
    step_usd = step_cents // _CENTS_PER_USD
    sign = -1 if cents < 0 else 1
    buckets = (abs(cents) + step_cents // 2) // step_cents
    return sign * buckets * step_usd


class CategoryBucket(BaseModel):
    """Coarsened category spend bucket safe for outbound advisory prompts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category_id: str
    group_key: GroupKey
    amount_bucket_usd: int

    @field_validator("category_id")
    @classmethod
    def _validate_leaf_category(cls, value: str) -> str:
        if value not in LEAF_IDS:
            raise ValueError(f"category_id must be a leaf category in LEAF_IDS: {value!r}")
        return value


class OutboundPayloadV1(BaseModel):
    """Strict allow-listed v1 outbound advisory payload (zero PII, zero calendar dates)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal["v1"] = "v1"
    coarsen_mode: CoarsenMode = "bucket_100_usd"
    period_index: str
    income_bucket_usd: int
    needs_pct: int = Field(ge=0)
    wants_pct: int = Field(ge=0)
    savings_pct: int = Field(ge=-100, le=100)
    debt_pct: int = Field(ge=0)
    emergency_runway_months: int = Field(ge=0)
    categories: tuple[CategoryBucket, ...] = ()
    question: str = Field(default="", max_length=400)

    @field_validator("period_index")
    @classmethod
    def _validate_period_index(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("period_index must be a non-empty relative label")
        for pattern in _DATE_PATTERNS:
            if pattern.search(stripped):
                raise ValueError("period_index must not contain a calendar date or year")
        return stripped

    @field_validator("categories")
    @classmethod
    def _validate_categories(cls, value: tuple[CategoryBucket, ...]) -> tuple[CategoryBucket, ...]:
        for bucket in value:
            if bucket.category_id not in LEAF_IDS:
                raise ValueError(f"non-leaf category_id rejected: {bucket.category_id!r}")
        return value


@dataclass(frozen=True, slots=True)
class LeakViolation:
    """Single privacy firewall violation (never echoes the raw secret)."""

    rule: str
    detail: str


@dataclass(frozen=True, slots=True)
class LeakCheckResult:
    """Deterministic result of verifying an outbound payload for leaks."""

    passed: bool
    violations: tuple[LeakViolation, ...]
    payload_sha256: str


def _luhn_valid(digits: str) -> bool:
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        val = ord(ch) - ord("0")
        if idx % 2 == 1:
            val *= 2
            if val > _LUHN_DOUBLE_THRESHOLD:
                val -= _LUHN_DOUBLE_THRESHOLD
        total += val
    return total % 10 == 0


def _has_luhn_card_number(text: str) -> bool:
    for match in _RE_LUHN_CANDIDATE.finditer(text):
        digits = "".join(ch for ch in match.group(0) if ch.isdigit())
        if _LUHN_MIN_DIGITS <= len(digits) <= _LUHN_MAX_DIGITS and _luhn_valid(digits):
            return True
    return False


def verify_no_leaks(
    payload: OutboundPayloadV1,
    *,
    blocklist_terms: Sequence[str] = (),
) -> LeakCheckResult:
    """Deterministically verify an OutboundPayloadV1 contains no PII, secrets, or injections."""
    serialized = payload.model_dump_json()
    payload_sha256 = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    lowered = serialized.casefold()
    violations: list[LeakViolation] = []

    if _RE_SEVEN_PLUS_DIGITS.search(serialized):
        violations.append(
            LeakViolation(
                rule="long_digit_sequence",
                detail="Detected 7 or more consecutive digits resembling an account or routing number.",
            )
        )

    if _has_luhn_card_number(serialized):
        violations.append(
            LeakViolation(
                rule="luhn_card_number",
                detail="Detected a Luhn-valid 13-19 digit payment card sequence.",
            )
        )

    if _RE_SSN.search(serialized):
        violations.append(
            LeakViolation(
                rule="ssn_pattern",
                detail="Detected a US Social Security Number pattern.",
            )
        )

    if _RE_EMAIL.search(serialized):
        violations.append(
            LeakViolation(
                rule="email_address",
                detail="Detected an email address pattern.",
            )
        )

    if _RE_US_PHONE.search(serialized):
        violations.append(
            LeakViolation(
                rule="us_phone_number",
                detail="Detected a US phone number pattern.",
            )
        )

    for idx, term in enumerate(blocklist_terms, start=1):
        cleaned = term.strip()
        # Whole words only: the name "Mark" must not block the word "market". Underscores
        # count as separators ("acme_corp") and a plural still matches ("Acmes").
        word = re.escape(cleaned.casefold())
        if cleaned and re.search(rf"(?<![^\W_]){word}(?:e?s)?(?![^\W_])", lowered):
            violations.append(
                LeakViolation(
                    rule="blocklist_term",
                    detail=f"Detected blocked personal term #{idx} in outbound payload.",
                )
            )

    if any(marker in lowered for marker in _PROMPT_INJECTION_MARKERS):
        violations.append(
            LeakViolation(
                rule="prompt_injection",
                detail="Detected a prompt-injection marker in outbound payload.",
            )
        )

    return LeakCheckResult(
        passed=len(violations) == 0,
        violations=tuple(violations),
        payload_sha256=payload_sha256,
    )


# Words every payload carries (keys and fixed values): never treated as a person's name.
_PAYLOAD_WORDS: tuple[str, ...] = (
    *OutboundPayloadV1.model_fields,
    *CategoryBucket.model_fields,
    *get_args(CoarsenMode),
    *get_args(GroupKey),
    "v1",
)


def build_outbound_payload(  # noqa: PLR0912
    vault: Vault,
    *,
    question: str = "",
    mode: CoarsenMode = "bucket_100_usd",
    blocklist_terms: Sequence[str] = (),
) -> tuple[OutboundPayloadV1, LeakCheckResult]:
    """Build a strictly coarsened OutboundPayloadV1 from an unlocked vault and verify no leaks."""
    health = compute_financial_health(vault)

    with vault.read() as conn:
        repos = Repos(conn)
        excluded = excluded_account_ids(repos)
        # Transactions of excluded accounts drop out below: their account is not in accounts_by_id.
        accounts = [
            a for a in repos.list_accounts(active_only=True) if a.account_id not in excluded
        ]
        statements = repos.list_statements()
        transactions = [t for t in repos.list_transactions() if t.account_id not in excluded]
        split_parts: dict[str, list[tuple[str, int]]] = {}
        for split in repos.list_all_transaction_splits():
            split_parts.setdefault(split.tx_id, []).append((split.category_id, split.amount_cents))
        # Holder names are PII: any of them in the payload (e.g. in the question) fails the check.
        holder_terms = holder_name_terms(repos, reserved=_PAYLOAD_WORDS)

    accounts_by_id = {a.account_id: a for a in accounts}
    recon_by_statement = {s.statement_id: s.recon_status for s in statements}

    cat_totals: dict[str, int] = {}
    cat_counts: dict[str, int] = {}

    if transactions:
        latest_tx_date = max(date.fromisoformat(t.tx_date) for t in transactions)
        last_day = calendar.monthrange(latest_tx_date.year, latest_tx_date.month)[1]
        month_start = date(latest_tx_date.year, latest_tx_date.month, 1)
        month_end = date(latest_tx_date.year, latest_tx_date.month, last_day)

        for tx in transactions:
            tx_dt = date.fromisoformat(tx.tx_date)
            if tx_dt < month_start or tx_dt > month_end:
                continue
            if recon_by_statement.get(tx.statement_id, "pending") == "mismatch":
                continue
            if tx.direction not in ("outflow", "contra_expense"):
                continue
            acct = accounts_by_id.get(tx.account_id)
            if acct is None:
                continue
            for category_id, amount_cents in split_parts.get(
                tx.tx_id, [(tx.category_id, tx.amount_cents)]
            ):
                if category_id not in LEAF_IDS:
                    continue
                signed_user = user_cents(AccountClass(acct.account_class), amount_cents)
                spend_delta = -signed_user
                cat_totals[category_id] = cat_totals.get(category_id, 0) + spend_delta
                cat_counts[category_id] = cat_counts.get(category_id, 0) + 1

    buckets: list[CategoryBucket] = []
    for cat_id, total_cents in cat_totals.items():
        if cat_counts.get(cat_id, 0) < _MIN_CATEGORY_TX_COUNT:
            continue
        if abs(total_cents) < _SUPPRESS_THRESHOLD_CENTS:
            continue
        group_key = CATEGORY_GROUP_BY_ID.get(cat_id)
        if group_key is None:
            continue
        buckets.append(
            CategoryBucket(
                category_id=cat_id,
                group_key=group_key,
                amount_bucket_usd=coarsen_cents(total_cents, mode),
            )
        )

    buckets.sort(key=lambda b: (-b.amount_bucket_usd, b.category_id))

    clamped_savings_pct = max(-100, min(100, health.savings_pct))
    payload = OutboundPayloadV1(
        coarsen_mode=mode,
        period_index="Period 1",
        income_bucket_usd=coarsen_cents(health.income_cents, mode),
        needs_pct=max(0, health.needs_pct),
        wants_pct=max(0, health.wants_pct),
        savings_pct=clamped_savings_pct,
        debt_pct=max(0, health.debt_pct),
        emergency_runway_months=max(0, health.emergency_runway_months),
        categories=tuple(buckets),
        question=question,
    )
    leak_result = verify_no_leaks(payload, blocklist_terms=(*blocklist_terms, *holder_terms))
    return payload, leak_result
