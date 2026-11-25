"""Declarative YAML CSV profile registry and statement parser."""

from __future__ import annotations

import csv
import io
import re
from datetime import datetime
from pathlib import Path
from typing import Literal

import yaml
from paydar_contracts.parse import (
    AccountHint,
    AccountType,
    BalanceSource,
    ParsedRow,
    ParsedStatement,
    ParseResult,
)
from pydantic import BaseModel, ConfigDict, model_validator

from paydar_parser.ofx import parse_amount_cents

SignConvention = Literal["as_is", "negate"]
RowOrder = Literal["oldest_first", "newest_first"]
_MAX_DESC_LEN = 500


class Profile(BaseModel):
    """Declarative CSV bank export profile."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    profile_id: str
    institution_key: str
    account_type: AccountType
    header_columns: list[str]
    date_column: str
    post_date_column: str | None = None
    description_column: str
    amount_column: str | None = None
    debit_column: str | None = None
    credit_column: str | None = None
    balance_column: str | None = None
    date_format: str = "%m/%d/%Y"
    sign_convention: SignConvention = "as_is"
    balance_sign: SignConvention = "as_is"
    row_order: RowOrder = "oldest_first"
    filename_pattern: str | None = None

    @model_validator(mode="after")
    def _check_amount_columns(self) -> Profile:
        has_single = self.amount_column is not None
        has_split = self.debit_column is not None and self.credit_column is not None
        if not has_single and not has_split:
            msg = "Profile must define either amount_column or both debit_column and credit_column"
            raise ValueError(msg)
        return self


def _normalize_header(columns: list[str]) -> tuple[str, ...]:
    return tuple(col.strip().lower() for col in columns)


class ProfileRegistry:
    """Registry of CSV bank profiles with header + filename matching."""

    def __init__(self, profiles: list[Profile]) -> None:
        self._profiles = tuple(profiles)

    @property
    def profiles(self) -> tuple[Profile, ...]:
        return self._profiles

    def match(self, header: list[str], filename: str) -> Profile | None:
        """Return the best matching profile for a CSV header and filename."""
        norm_header = _normalize_header(header)
        header_matches = [
            p for p in self._profiles if _normalize_header(p.header_columns) == norm_header
        ]
        if not header_matches:
            return None

        filename_lower = filename.lower()
        pattern_matches = [
            p
            for p in header_matches
            if p.filename_pattern is not None
            and re.search(p.filename_pattern, filename, re.IGNORECASE) is not None
        ]
        if pattern_matches:
            return pattern_matches[0]

        institution_matches = [
            p
            for p in header_matches
            if p.filename_pattern is None
            and p.institution_key != "generic"
            and p.institution_key.lower() in filename_lower
        ]
        if institution_matches:
            return institution_matches[0]

        unrestricted = [p for p in header_matches if p.filename_pattern is None]
        if not unrestricted:
            return None

        non_generic = [p for p in unrestricted if p.institution_key != "generic"]
        if non_generic:
            return non_generic[0]
        return unrestricted[0]


def load_profiles(profiles_dir: Path) -> ProfileRegistry:
    """Load all YAML CSV profiles from a directory."""
    profiles: list[Profile] = []
    for path in sorted(profiles_dir.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            msg = f"Invalid profile YAML in {path}"
            raise ValueError(msg)
        profiles.append(Profile.model_validate(raw))
    return ProfileRegistry(profiles)


def _decode_csv(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _extract_row_amount(row: dict[str, str], profile: Profile) -> int:
    if profile.amount_column is not None:
        amount_cents = parse_amount_cents(row[profile.amount_column])
    elif profile.debit_column is not None and profile.credit_column is not None:
        debit_raw = row.get(profile.debit_column, "").strip()
        credit_raw = row.get(profile.credit_column, "").strip()
        debit = parse_amount_cents(debit_raw) if debit_raw else 0
        credit = parse_amount_cents(credit_raw) if credit_raw else 0
        amount_cents = credit - debit
    else:
        msg = "Profile missing amount column configuration"
        raise ValueError(msg)

    if profile.sign_convention == "negate":
        amount_cents = -amount_cents
    return amount_cents


def parse_csv(
    data: bytes,
    profile: Profile,
    *,
    job_id: str,
    file_sha256: str,
) -> ParseResult:
    """Parse a CSV statement using a declarative bank profile."""
    text = _decode_csv(data)
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        msg = "CSV has no header row"
        raise ValueError(msg)

    parsed_entries: list[tuple[ParsedRow, int | None]] = []
    for raw_row in reader:
        cleaned_row = {
            k.strip(): (v.strip() if v is not None else "")
            for k, v in raw_row.items()
            if k is not None
        }
        if not any(cleaned_row.values()):
            continue

        tx_date_val = datetime.strptime(
            cleaned_row[profile.date_column], profile.date_format
        ).date()
        if profile.post_date_column is not None and cleaned_row.get(profile.post_date_column):
            post_date = datetime.strptime(
                cleaned_row[profile.post_date_column], profile.date_format
            ).date()
            tx_date = tx_date_val
        else:
            post_date = tx_date_val
            tx_date = None

        raw_desc = cleaned_row[profile.description_column] or "UNKNOWN"
        amount_cents = _extract_row_amount(cleaned_row, profile)

        running_bal: int | None = None
        if profile.balance_column is not None and cleaned_row.get(profile.balance_column):
            running_bal = parse_amount_cents(cleaned_row[profile.balance_column])
            if profile.balance_sign == "negate":
                running_bal = -running_bal

        parsed_entries.append(
            (
                ParsedRow(
                    post_date=post_date,
                    tx_date=tx_date,
                    amount_cents=amount_cents,
                    raw_description=raw_desc[:_MAX_DESC_LEN],
                ),
                running_bal,
            )
        )

    if not parsed_entries:
        msg = "CSV contains no transaction rows"
        raise ValueError(msg)

    if profile.row_order == "newest_first":
        parsed_entries.reverse()

    rows = [entry[0] for entry in parsed_entries]
    balances = [entry[1] for entry in parsed_entries]

    opening_balance_cents: int | None = None
    closing_balance_cents: int | None = None
    balance_source: BalanceSource = "none"
    if balances[0] is not None and balances[-1] is not None:
        opening_balance_cents = balances[0] - rows[0].amount_cents
        closing_balance_cents = balances[-1]
        balance_source = "running_balance"

    statement = ParsedStatement(
        account_hint=AccountHint(
            institution_key=profile.institution_key,
            account_type=profile.account_type,
        ),
        period_start=min(r.post_date for r in rows),
        period_end=max(r.post_date for r in rows),
        opening_balance_cents=opening_balance_cents,
        closing_balance_cents=closing_balance_cents,
        balance_source=balance_source,
        rows=rows,
    )

    return ParseResult(
        job_id=job_id,
        file_sha256=file_sha256,
        parser_id=f"csv:{profile.profile_id}",
        file_format="csv",
        statements=[statement],
    )
