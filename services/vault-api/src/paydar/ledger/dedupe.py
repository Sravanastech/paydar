"""Deterministic PII masking, merchant normalization, and deduplication keys."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from datetime import date

from paydar.ledger.models import TxStatus

_MIN_CARD_DIGITS = 13
_MAX_CARD_DIGITS = 19
_LUHN_MOD = 10
_LUHN_THRESHOLD = 9
_LAST4_LEN = 4
_MERCHANT_MAX_LEN = 40
_MASK_PREFIX = "••••"

_LABELED_NUMBER_RE = re.compile(
    r"(?i)\b(?P<label>(?:ACCT|CARD|ROUTING)(?:\s*(?:#|:|NO\.?|NUM(?:BER)?))?\s*)"
    r"(?P<digits>\d(?:[\s-]?\d){3,})"
)
_CARD_CANDIDATE_RE = re.compile(r"(?<!\d)(?:\d[\s-]?){12,18}\d(?!\d)")
_HASH_NOISE_RE = re.compile(r"[^A-Z0-9\s]+")
_MERCHANT_PREFIX_RE = re.compile(
    r"^(?:POS\s+PURCHASE|DEBIT\s+CARD\s+PURCHASE|CHECKCARD|SQ\s*\*|TST\s*\*|PAYPAL\s*\*)\s*",
    re.IGNORECASE,
)
_STORE_NUM_RE = re.compile(r"(?:\s+#\d+\b)")
_MERCHANT_NOISE_RE = re.compile(r"[^A-Z0-9\s&'\-•]+")


def _is_luhn_valid(digits: str) -> bool:
    total = 0
    for idx, ch in enumerate(digits[::-1]):
        digit = int(ch)
        if idx % 2 == 1:
            digit *= 2
            if digit > _LUHN_THRESHOLD:
                digit -= _LUHN_THRESHOLD
        total += digit
    return total % _LUHN_MOD == 0


def _mask_labeled(match: re.Match[str]) -> str:
    label = match.group("label")
    digits = re.sub(r"[\s-]+", "", match.group("digits"))
    return f"{label}{_MASK_PREFIX}{digits[-_LAST4_LEN:]}"


def _mask_luhn_run(match: re.Match[str]) -> str:
    raw = match.group(0)
    digits = re.sub(r"[\s-]+", "", raw)
    if _MIN_CARD_DIGITS <= len(digits) <= _MAX_CARD_DIGITS and _is_luhn_valid(digits):
        return f"{_MASK_PREFIX}{digits[-_LAST4_LEN:]}"
    return raw


def mask_card_numbers(text: str) -> str:
    """Mask Luhn-valid 13-19 digit card numbers and ACCT/CARD/ROUTING numbers."""
    masked = _LABELED_NUMBER_RE.sub(_mask_labeled, text)
    return _CARD_CANDIDATE_RE.sub(_mask_luhn_run, masked)


def normalize_for_hash(desc: str) -> str:
    """Uppercase, strip punctuation noise, and collapse whitespace for hashing."""
    cleaned = _HASH_NOISE_RE.sub(" ", desc.upper())
    return " ".join(cleaned.split())


def normalize_merchant(desc: str) -> str:
    """Return a clean human-readable merchant key (at most 40 characters)."""
    masked = mask_card_numbers(desc).upper()
    stripped = _MERCHANT_PREFIX_RE.sub("", masked.strip())
    stripped = _STORE_NUM_RE.sub("", stripped)
    cleaned = _MERCHANT_NOISE_RE.sub(" ", stripped)
    collapsed = " ".join(cleaned.split()).strip("-")
    return collapsed[:_MERCHANT_MAX_LEN].rstrip()


def assign_occurrence_indexes(keys: Sequence[tuple[str, date, int, str]]) -> list[int]:
    """Assign 0-based occurrence indexes for identical (account, date, amount, desc) tuples."""
    counts: dict[tuple[str, date, int, str], int] = {}
    indexes: list[int] = []
    for key in keys:
        idx = counts.get(key, 0)
        indexes.append(idx)
        counts[key] = idx + 1
    return indexes


def dedupe_key(  # noqa: PLR0913
    *,
    account_id: str,
    fitid: str | None,
    status: TxStatus,
    post_date: date,
    tx_date: date,
    amount_cents: int,
    norm_desc: str,
    occurrence_index: int,
) -> str:
    """Build a deterministic deduplication key with namespace prefix."""
    if fitid is not None and fitid.strip():
        payload = f"{account_id}|{fitid.strip()}"
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        return f"fitid:{digest}"

    if status is TxStatus.PENDING:
        payload = (
            f"{account_id}|{tx_date.isoformat()}|{amount_cents}|{norm_desc}|{occurrence_index}"
        )
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        return f"pend:{digest}"

    payload = f"{account_id}|{post_date.isoformat()}|{amount_cents}|{norm_desc}|{occurrence_index}"
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return f"h1:{digest}"
