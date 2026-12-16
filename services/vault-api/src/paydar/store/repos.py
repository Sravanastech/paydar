"""Typed CRUD repositories for Paydar vault tables."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from paydar_contracts.clock import Clock, SystemClock, utc_ts
from paydar_contracts.ids import new_ulid
from paydar_contracts.parse import ParsedHolding


@dataclass(frozen=True, slots=True)
class CategoryRow:
    category_id: str
    name: str
    parent_id: str | None
    is_container: bool
    group_key: str | None
    sort_order: int
    is_active: bool


@dataclass(frozen=True, slots=True)
class AccountRow:
    account_id: str
    display_label: str
    institution_key: str
    account_class: str
    account_type: str
    last4: str | None
    owner_label: str | None
    include_in_sts: bool
    is_active: bool
    created_at: str


@dataclass(frozen=True, slots=True)
class NewAccount:
    display_label: str
    institution_key: str
    account_class: str
    account_type: str
    account_id: str | None = None
    last4: str | None = None
    owner_label: str | None = None
    include_in_sts: bool = True


@dataclass(frozen=True, slots=True)
class IngestionLogRow:
    file_sha256: str
    source_name_hint: str
    file_format: str | None
    parser_id: str | None
    status: str
    lifecycle: str
    attention_reason: str | None
    error_code: str | None
    rows_parsed: int
    rows_inserted: int
    rows_duplicate: int
    first_seen_at: str
    processed_at: str | None


@dataclass(frozen=True, slots=True)
class NewIngestionLog:
    file_sha256: str
    source_name_hint: str
    status: str = "pending"
    lifecycle: str = "detected"
    file_format: str | None = None
    parser_id: str | None = None
    attention_reason: str | None = None
    error_code: str | None = None
    rows_parsed: int = 0
    rows_inserted: int = 0
    rows_duplicate: int = 0
    processed_at: str | None = None


@dataclass(frozen=True, slots=True)
class StatementFileRow:
    file_sha256: str
    media_type: str
    content: bytes
    stored_at: str


@dataclass(frozen=True, slots=True)
class StatementRow:
    statement_id: str
    account_id: str
    file_sha256: str
    period_start: str
    period_end: str
    opening_balance_cents: int | None
    closing_balance_cents: int | None
    balance_source: str
    recon_status: str
    recon_expected_cents: int | None
    recon_computed_cents: int | None
    recon_delta_cents: int | None
    created_at: str
    holder_names_raw: str | None = None


@dataclass(frozen=True, slots=True)
class HoldingRow:
    holding_id: str
    statement_id: str
    account_id: str
    as_of: str
    symbol: str | None
    description: str
    security_type: str
    quantity: str
    unit_price: str | None
    market_value_cents: int
    cost_basis_cents: int | None


@dataclass(frozen=True, slots=True)
class NewStatement:
    account_id: str
    file_sha256: str
    period_start: str
    period_end: str
    balance_source: str = "none"
    statement_id: str | None = None
    opening_balance_cents: int | None = None
    closing_balance_cents: int | None = None
    recon_status: str = "pending"
    recon_expected_cents: int | None = None
    recon_computed_cents: int | None = None
    recon_delta_cents: int | None = None
    holder_names_raw: str | None = None


@dataclass(frozen=True, slots=True)
class TransactionRow:
    tx_id: str
    account_id: str
    statement_id: str
    status: str
    tx_date: str
    post_date: str
    raw_description: str
    normalized_merchant: str
    amount_cents: int
    fitid: str | None
    dedupe_key: str
    occurrence_index: int
    category_id: str
    direction: str
    transfer_status: str
    matched_tx_id: str | None
    categorization_source: str
    needs_review: bool
    review_reason: str | None
    is_reimbursable: bool
    note: str | None


@dataclass(frozen=True, slots=True)
class NewTransaction:
    account_id: str
    statement_id: str
    tx_date: str
    post_date: str
    raw_description: str
    normalized_merchant: str
    amount_cents: int
    dedupe_key: str
    direction: str
    tx_id: str | None = None
    status: str = "posted"
    fitid: str | None = None
    occurrence_index: int = 0
    category_id: str = "uncategorized"
    transfer_status: str = "n_a"
    matched_tx_id: str | None = None
    categorization_source: str = "uncategorized"
    needs_review: bool = True
    review_reason: str | None = None
    is_reimbursable: bool = False
    note: str | None = None


@dataclass(frozen=True, slots=True)
class CategorizationRuleRow:
    rule_id: str
    pattern: str
    match_type: str
    category_id: str
    source: str
    priority: int
    hit_count: int
    is_active: bool
    created_at: str


@dataclass(frozen=True, slots=True)
class NewCategorizationRule:
    pattern: str
    match_type: str
    category_id: str
    rule_id: str | None = None
    source: str = "user"
    priority: int = 100


@dataclass(frozen=True, slots=True)
class CategoryBudgetRow:
    budget_id: int
    category_id: str
    period_kind: str
    limit_cents: int


@dataclass(frozen=True, slots=True)
class AuditEventRow:
    seq: int
    ts: str
    event_type: str
    subject_id: str | None
    payload_json: str
    prev_hash: str
    entry_hash: str


@dataclass(frozen=True, slots=True)
class ManualBalanceRow:
    item_id: str
    label: str
    item_class: str
    item_type: str
    balance_cents: int
    apr_bps: int
    min_payment_cents: int
    updated_at: str


@dataclass(frozen=True, slots=True)
class NewManualBalance:
    label: str
    item_class: str
    item_type: str
    balance_cents: int
    apr_bps: int = 0
    min_payment_cents: int = 0


@dataclass(frozen=True, slots=True)
class PayrollProfileRow:
    profile_id: int
    gross_pay_cents: int
    pre_tax_401k_cents: int
    pre_tax_hsa_cents: int
    pre_tax_other_cents: int
    taxes_withheld_cents: int
    cadence: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class UpsertPayrollProfile:
    gross_pay_cents: int
    pre_tax_401k_cents: int = 0
    pre_tax_hsa_cents: int = 0
    pre_tax_other_cents: int = 0
    taxes_withheld_cents: int = 0
    cadence: str = "biweekly"


@dataclass(frozen=True, slots=True)
class PersonRow:
    person_id: str
    display_name: str
    relationship: str
    include_in_totals: bool
    created_at: str


@dataclass(frozen=True, slots=True)
class NewPerson:
    display_name: str
    relationship: str
    include_in_totals: bool = True
    person_id: str | None = None


@dataclass(frozen=True, slots=True)
class AccountHolderRow:
    account_id: str
    person_id: str
    role: str


@dataclass(frozen=True, slots=True)
class HolderReviewRow:
    statement_id: str
    file_sha256: str
    account_id: str
    holder_names_raw: str
    parsed_statement_json: str
    created_at: str
    inbox_mode: str | None = None


@dataclass(frozen=True, slots=True)
class TagRow:
    tag_id: str
    name: str


@dataclass(frozen=True, slots=True)
class TransactionSplitRow:
    split_id: str
    tx_id: str
    category_id: str
    amount_cents: int
    note: str | None


@dataclass(frozen=True, slots=True)
class NewTransactionSplit:
    category_id: str
    amount_cents: int
    note: str | None = None


@dataclass(frozen=True, slots=True)
class BudgetMonthRow:
    category_id: str
    month: str
    assigned_cents: int


@dataclass(frozen=True, slots=True)
class GoalRow:
    goal_id: str
    name: str
    kind: str
    target_cents: int
    target_date: str | None
    linked_account_id: str | None
    linked_manual_item_id: str | None
    monthly_contribution_cents: int
    archived: bool
    created_at: str


@dataclass(frozen=True, slots=True)
class NewGoal:
    name: str
    kind: str
    target_cents: int
    target_date: str | None = None
    linked_account_id: str | None = None
    linked_manual_item_id: str | None = None
    monthly_contribution_cents: int = 0
    goal_id: str | None = None


@dataclass(frozen=True, slots=True)
class GoalContributionRow:
    goal_id: str
    month: str
    amount_cents: int


@dataclass(frozen=True, slots=True)
class AlertRow:
    alert_id: str
    kind: str
    severity: str
    ref_id: str | None
    dedupe_key: str
    created_at: str
    read_at: str | None
    dismissed_at: str | None


@dataclass(frozen=True, slots=True)
class NewAlert:
    kind: str
    severity: str
    dedupe_key: str
    ref_id: str | None = None


@dataclass(frozen=True, slots=True)
class AlertRuleRow:
    kind: str
    enabled: bool
    threshold_cents: int | None


def _row_to_category(row: sqlite3.Row) -> CategoryRow:
    return CategoryRow(
        category_id=str(row["category_id"]),
        name=str(row["name"]),
        parent_id=str(row["parent_id"]) if row["parent_id"] is not None else None,
        is_container=bool(row["is_container"]),
        group_key=str(row["group_key"]) if row["group_key"] is not None else None,
        sort_order=int(row["sort_order"]),
        is_active=bool(row["is_active"]),
    )


def _row_to_account(row: sqlite3.Row) -> AccountRow:
    return AccountRow(
        account_id=str(row["account_id"]),
        display_label=str(row["display_label"]),
        institution_key=str(row["institution_key"]),
        account_class=str(row["account_class"]),
        account_type=str(row["account_type"]),
        last4=str(row["last4"]) if row["last4"] is not None else None,
        owner_label=str(row["owner_label"]) if row["owner_label"] is not None else None,
        include_in_sts=bool(row["include_in_sts"]),
        is_active=bool(row["is_active"]),
        created_at=str(row["created_at"]),
    )


def _row_to_ingestion_log(row: sqlite3.Row) -> IngestionLogRow:
    return IngestionLogRow(
        file_sha256=str(row["file_sha256"]),
        source_name_hint=str(row["source_name_hint"]),
        file_format=str(row["file_format"]) if row["file_format"] is not None else None,
        parser_id=str(row["parser_id"]) if row["parser_id"] is not None else None,
        status=str(row["status"]),
        lifecycle=str(row["lifecycle"]),
        attention_reason=(
            str(row["attention_reason"]) if row["attention_reason"] is not None else None
        ),
        error_code=str(row["error_code"]) if row["error_code"] is not None else None,
        rows_parsed=int(row["rows_parsed"]),
        rows_inserted=int(row["rows_inserted"]),
        rows_duplicate=int(row["rows_duplicate"]),
        first_seen_at=str(row["first_seen_at"]),
        processed_at=str(row["processed_at"]) if row["processed_at"] is not None else None,
    )


def _row_to_statement(row: sqlite3.Row) -> StatementRow:
    return StatementRow(
        statement_id=str(row["statement_id"]),
        account_id=str(row["account_id"]),
        file_sha256=str(row["file_sha256"]),
        period_start=str(row["period_start"]),
        period_end=str(row["period_end"]),
        opening_balance_cents=(
            int(row["opening_balance_cents"]) if row["opening_balance_cents"] is not None else None
        ),
        closing_balance_cents=(
            int(row["closing_balance_cents"]) if row["closing_balance_cents"] is not None else None
        ),
        balance_source=str(row["balance_source"]),
        recon_status=str(row["recon_status"]),
        recon_expected_cents=(
            int(row["recon_expected_cents"]) if row["recon_expected_cents"] is not None else None
        ),
        recon_computed_cents=(
            int(row["recon_computed_cents"]) if row["recon_computed_cents"] is not None else None
        ),
        recon_delta_cents=(
            int(row["recon_delta_cents"]) if row["recon_delta_cents"] is not None else None
        ),
        created_at=str(row["created_at"]),
        holder_names_raw=(
            str(row["holder_names_raw"]) if row["holder_names_raw"] is not None else None
        ),
    )


def _row_to_transaction(row: sqlite3.Row) -> TransactionRow:
    return TransactionRow(
        tx_id=str(row["tx_id"]),
        account_id=str(row["account_id"]),
        statement_id=str(row["statement_id"]),
        status=str(row["status"]),
        tx_date=str(row["tx_date"]),
        post_date=str(row["post_date"]),
        raw_description=str(row["raw_description"]),
        normalized_merchant=str(row["normalized_merchant"]),
        amount_cents=int(row["amount_cents"]),
        fitid=str(row["fitid"]) if row["fitid"] is not None else None,
        dedupe_key=str(row["dedupe_key"]),
        occurrence_index=int(row["occurrence_index"]),
        category_id=str(row["category_id"]),
        direction=str(row["direction"]),
        transfer_status=str(row["transfer_status"]),
        matched_tx_id=str(row["matched_tx_id"]) if row["matched_tx_id"] is not None else None,
        categorization_source=str(row["categorization_source"]),
        needs_review=bool(row["needs_review"]),
        review_reason=str(row["review_reason"]) if row["review_reason"] is not None else None,
        is_reimbursable=bool(row["is_reimbursable"]),
        note=str(row["note"]) if row["note"] is not None else None,
    )


def _row_to_rule(row: sqlite3.Row) -> CategorizationRuleRow:
    return CategorizationRuleRow(
        rule_id=str(row["rule_id"]),
        pattern=str(row["pattern"]),
        match_type=str(row["match_type"]),
        category_id=str(row["category_id"]),
        source=str(row["source"]),
        priority=int(row["priority"]),
        hit_count=int(row["hit_count"]),
        is_active=bool(row["is_active"]),
        created_at=str(row["created_at"]),
    )


def _row_to_manual_balance(row: sqlite3.Row) -> ManualBalanceRow:
    return ManualBalanceRow(
        item_id=str(row["item_id"]),
        label=str(row["label"]),
        item_class=str(row["item_class"]),
        item_type=str(row["item_type"]),
        balance_cents=int(row["balance_cents"]),
        apr_bps=int(row["apr_bps"]),
        min_payment_cents=int(row["min_payment_cents"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_payroll_profile(row: sqlite3.Row) -> PayrollProfileRow:
    return PayrollProfileRow(
        profile_id=int(row["profile_id"]),
        gross_pay_cents=int(row["gross_pay_cents"]),
        pre_tax_401k_cents=int(row["pre_tax_401k_cents"]),
        pre_tax_hsa_cents=int(row["pre_tax_hsa_cents"]),
        pre_tax_other_cents=int(row["pre_tax_other_cents"]),
        taxes_withheld_cents=int(row["taxes_withheld_cents"]),
        cadence=str(row["cadence"]),
        updated_at=str(row["updated_at"]),
    )


def _opt_str(value: object) -> str | None:
    return str(value) if value is not None else None


def _row_to_holder_review(row: sqlite3.Row) -> HolderReviewRow:
    return HolderReviewRow(
        statement_id=str(row["statement_id"]),
        file_sha256=str(row["file_sha256"]),
        account_id=str(row["account_id"]),
        holder_names_raw=str(row["holder_names_raw"]),
        parsed_statement_json=str(row["parsed_statement_json"]),
        created_at=str(row["created_at"]),
        inbox_mode=str(row["inbox_mode"]) if row["inbox_mode"] is not None else None,
    )


def _row_to_person(row: sqlite3.Row) -> PersonRow:
    return PersonRow(
        person_id=str(row["person_id"]),
        display_name=str(row["display_name"]),
        relationship=str(row["relationship"]),
        include_in_totals=bool(row["include_in_totals"]),
        created_at=str(row["created_at"]),
    )


def _row_to_split(row: sqlite3.Row) -> TransactionSplitRow:
    return TransactionSplitRow(
        split_id=str(row["split_id"]),
        tx_id=str(row["tx_id"]),
        category_id=str(row["category_id"]),
        amount_cents=int(row["amount_cents"]),
        note=_opt_str(row["note"]),
    )


def _row_to_goal(row: sqlite3.Row) -> GoalRow:
    return GoalRow(
        goal_id=str(row["goal_id"]),
        name=str(row["name"]),
        kind=str(row["kind"]),
        target_cents=int(row["target_cents"]),
        target_date=_opt_str(row["target_date"]),
        linked_account_id=_opt_str(row["linked_account_id"]),
        linked_manual_item_id=_opt_str(row["linked_manual_item_id"]),
        monthly_contribution_cents=int(row["monthly_contribution_cents"]),
        archived=bool(row["archived"]),
        created_at=str(row["created_at"]),
    )


def _row_to_alert(row: sqlite3.Row) -> AlertRow:
    return AlertRow(
        alert_id=str(row["alert_id"]),
        kind=str(row["kind"]),
        severity=str(row["severity"]),
        ref_id=_opt_str(row["ref_id"]),
        dedupe_key=str(row["dedupe_key"]),
        created_at=str(row["created_at"]),
        read_at=_opt_str(row["read_at"]),
        dismissed_at=_opt_str(row["dismissed_at"]),
    )


class Repos:
    """Typed data access layer bound to an active SQLite connection."""

    def __init__(self, conn: sqlite3.Connection, *, clock: Clock | None = None) -> None:
        self._conn = conn
        self._clock = clock or SystemClock()

    # -- Categories --

    def list_categories(self, *, active_only: bool = True) -> list[CategoryRow]:
        sql = "SELECT * FROM categories"
        if active_only:
            sql += " WHERE is_active = 1"
        sql += " ORDER BY sort_order ASC, category_id ASC"
        return [_row_to_category(r) for r in self._conn.execute(sql).fetchall()]

    def get_category(self, category_id: str) -> CategoryRow | None:
        row = self._conn.execute(
            "SELECT * FROM categories WHERE category_id = ?", (category_id,)
        ).fetchone()
        return _row_to_category(row) if row is not None else None

    def upsert_category(self, category: CategoryRow) -> None:
        self._conn.execute(
            """
            INSERT INTO categories (
                category_id, name, parent_id, is_container, group_key, sort_order, is_active
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(category_id) DO UPDATE SET
                name = excluded.name,
                parent_id = excluded.parent_id,
                is_container = excluded.is_container,
                group_key = excluded.group_key,
                sort_order = excluded.sort_order,
                is_active = excluded.is_active
            """,
            (
                category.category_id,
                category.name,
                category.parent_id,
                1 if category.is_container else 0,
                category.group_key,
                category.sort_order,
                1 if category.is_active else 0,
            ),
        )

    # -- Accounts --

    def create_account(self, account: NewAccount) -> AccountRow:
        account_id = account.account_id or new_ulid(self._clock)
        created_at = utc_ts(self._clock.now())
        self._conn.execute(
            """
            INSERT INTO accounts (
                account_id, display_label, institution_key, account_class,
                account_type, last4, owner_label, include_in_sts, is_active, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                account_id,
                account.display_label,
                account.institution_key,
                account.account_class,
                account.account_type,
                account.last4,
                account.owner_label,
                1 if account.include_in_sts else 0,
                created_at,
            ),
        )
        created = self.get_account(account_id)
        assert created is not None  # noqa: S101
        return created

    def get_account(self, account_id: str) -> AccountRow | None:
        row = self._conn.execute(
            "SELECT * FROM accounts WHERE account_id = ?", (account_id,)
        ).fetchone()
        return _row_to_account(row) if row is not None else None

    def list_accounts(self, *, active_only: bool = True) -> list[AccountRow]:
        sql = "SELECT * FROM accounts"
        if active_only:
            sql += " WHERE is_active = 1"
        sql += " ORDER BY created_at ASC, account_id ASC"
        return [_row_to_account(r) for r in self._conn.execute(sql).fetchall()]

    def find_account_by_hint(
        self,
        institution_key: str,
        account_type: str,
        last4: str | None = None,
    ) -> AccountRow | None:
        if last4 is not None:
            row = self._conn.execute(
                """
                SELECT * FROM accounts
                WHERE institution_key = ? AND account_type = ? AND last4 = ? AND is_active = 1
                LIMIT 1
                """,
                (institution_key, account_type, last4),
            ).fetchone()
        else:
            row = self._conn.execute(
                """
                SELECT * FROM accounts
                WHERE institution_key = ? AND account_type = ? AND last4 IS NULL AND is_active = 1
                LIMIT 1
                """,
                (institution_key, account_type),
            ).fetchone()
        return _row_to_account(row) if row is not None else None

    def learn_last4(self, account_id: str, last4: str) -> None:
        """Record a printed account number on an account that had none.

        Never when another open account already carries that number: two accounts with one
        number would leave every later file for it unplaceable.
        """
        self._conn.execute(
            "UPDATE accounts SET last4 = ? WHERE account_id = ? AND last4 IS NULL "
            "AND NOT EXISTS (SELECT 1 FROM accounts WHERE last4 = ? AND is_active = 1 "
            "AND account_id != ?)",
            (last4, account_id, last4, account_id),
        )

    def update_account(
        self,
        account_id: str,
        *,
        display_label: str | None = None,
        include_in_sts: bool | None = None,
        is_active: bool | None = None,
        account_type: str | None = None,
    ) -> AccountRow | None:
        existing = self.get_account(account_id)
        if existing is None:
            return None
        self._conn.execute(
            """
            UPDATE accounts
            SET display_label = ?, include_in_sts = ?, is_active = ?, account_type = ?
            WHERE account_id = ?
            """,
            (
                display_label if display_label is not None else existing.display_label,
                1
                if (include_in_sts if include_in_sts is not None else existing.include_in_sts)
                else 0,
                1 if (is_active if is_active is not None else existing.is_active) else 0,
                account_type if account_type is not None else existing.account_type,
                account_id,
            ),
        )
        return self.get_account(account_id)

    # -- Ingestion Log --

    def upsert_ingestion_log(self, entry: NewIngestionLog) -> IngestionLogRow:
        now_ts = utc_ts(self._clock.now())
        self._conn.execute(
            """
            INSERT INTO ingestion_log (
                file_sha256, source_name_hint, file_format, parser_id, status,
                lifecycle, attention_reason, error_code,
                rows_parsed, rows_inserted, rows_duplicate,
                first_seen_at, processed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(file_sha256) DO UPDATE SET
                file_format = COALESCE(excluded.file_format, ingestion_log.file_format),
                parser_id = COALESCE(excluded.parser_id, ingestion_log.parser_id),
                status = excluded.status,
                lifecycle = excluded.lifecycle,
                attention_reason = excluded.attention_reason,
                error_code = excluded.error_code,
                rows_parsed = excluded.rows_parsed,
                rows_inserted = excluded.rows_inserted,
                rows_duplicate = excluded.rows_duplicate,
                processed_at = COALESCE(excluded.processed_at, ingestion_log.processed_at)
            """,
            (
                entry.file_sha256,
                entry.source_name_hint,
                entry.file_format,
                entry.parser_id,
                entry.status,
                entry.lifecycle,
                entry.attention_reason,
                entry.error_code,
                entry.rows_parsed,
                entry.rows_inserted,
                entry.rows_duplicate,
                now_ts,
                entry.processed_at,
            ),
        )
        saved = self.get_ingestion_log(entry.file_sha256)
        assert saved is not None  # noqa: S101
        return saved

    def get_ingestion_log(self, file_sha256: str) -> IngestionLogRow | None:
        row = self._conn.execute(
            "SELECT * FROM ingestion_log WHERE file_sha256 = ?", (file_sha256,)
        ).fetchone()
        return _row_to_ingestion_log(row) if row is not None else None

    def list_ingestion_logs(self, *, status: str | None = None) -> list[IngestionLogRow]:
        if status is not None:
            rows = self._conn.execute(
                "SELECT * FROM ingestion_log WHERE status = ? ORDER BY first_seen_at DESC",
                (status,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM ingestion_log ORDER BY first_seen_at DESC"
            ).fetchall()
        return [_row_to_ingestion_log(r) for r in rows]

    # -- Statement Files --

    def put_statement_file(
        self, file_sha256: str, media_type: str, content: bytes
    ) -> StatementFileRow:
        stored_at = utc_ts(self._clock.now())
        self._conn.execute(
            """
            INSERT INTO statement_files (file_sha256, media_type, content, stored_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(file_sha256) DO UPDATE SET
                media_type = excluded.media_type,
                content = excluded.content,
                stored_at = excluded.stored_at
            """,
            (file_sha256, media_type, content, stored_at),
        )
        return StatementFileRow(
            file_sha256=file_sha256,
            media_type=media_type,
            content=content,
            stored_at=stored_at,
        )

    def get_statement_file(self, file_sha256: str) -> StatementFileRow | None:
        row = self._conn.execute(
            "SELECT * FROM statement_files WHERE file_sha256 = ?", (file_sha256,)
        ).fetchone()
        if row is None:
            return None
        return StatementFileRow(
            file_sha256=str(row["file_sha256"]),
            media_type=str(row["media_type"]),
            content=bytes(row["content"]),
            stored_at=str(row["stored_at"]),
        )

    # -- Statements --

    def create_statement(self, stmt: NewStatement) -> StatementRow:
        statement_id = stmt.statement_id or new_ulid(self._clock)
        created_at = utc_ts(self._clock.now())
        self._conn.execute(
            """
            INSERT INTO statements (
                statement_id, account_id, file_sha256, period_start, period_end,
                opening_balance_cents, closing_balance_cents, balance_source,
                recon_status, recon_expected_cents, recon_computed_cents,
                recon_delta_cents, created_at, holder_names_raw
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                statement_id,
                stmt.account_id,
                stmt.file_sha256,
                stmt.period_start,
                stmt.period_end,
                stmt.opening_balance_cents,
                stmt.closing_balance_cents,
                stmt.balance_source,
                stmt.recon_status,
                stmt.recon_expected_cents,
                stmt.recon_computed_cents,
                stmt.recon_delta_cents,
                created_at,
                stmt.holder_names_raw,
            ),
        )
        created = self.get_statement(statement_id)
        assert created is not None  # noqa: S101
        return created

    def get_statement(self, statement_id: str) -> StatementRow | None:
        row = self._conn.execute(
            "SELECT * FROM statements WHERE statement_id = ?", (statement_id,)
        ).fetchone()
        return _row_to_statement(row) if row is not None else None

    def list_statements(self, *, account_id: str | None = None) -> list[StatementRow]:
        if account_id is not None:
            rows = self._conn.execute(
                "SELECT * FROM statements WHERE account_id = ? ORDER BY period_end DESC",
                (account_id,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM statements ORDER BY period_end DESC"
            ).fetchall()
        return [_row_to_statement(r) for r in rows]

    # -- Holdings --

    def add_holdings(
        self, statement_id: str, account_id: str, as_of: str, holdings: Sequence[ParsedHolding]
    ) -> None:
        self._conn.executemany(
            """
            INSERT INTO holdings (
                holding_id, statement_id, account_id, as_of, symbol, description,
                security_type, quantity, unit_price, market_value_cents, cost_basis_cents
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    new_ulid(self._clock),
                    statement_id,
                    account_id,
                    as_of,
                    h.symbol,
                    h.description,
                    h.security_type,
                    h.quantity,
                    h.unit_price,
                    h.market_value_cents,
                    h.cost_basis_cents,
                )
                for h in holdings
            ],
        )

    def list_holdings(self, *, statement_id: str | None = None) -> list[HoldingRow]:
        """Holdings of one statement, or of every statement, newest first."""
        if statement_id is not None:
            rows = self._conn.execute(
                "SELECT * FROM holdings WHERE statement_id = ? ORDER BY market_value_cents DESC",
                (statement_id,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM holdings ORDER BY as_of DESC, market_value_cents DESC"
            ).fetchall()
        return [
            HoldingRow(
                holding_id=str(r["holding_id"]),
                statement_id=str(r["statement_id"]),
                account_id=str(r["account_id"]),
                as_of=str(r["as_of"]),
                symbol=r["symbol"],
                description=str(r["description"]),
                security_type=str(r["security_type"]),
                quantity=str(r["quantity"]),
                unit_price=r["unit_price"],
                market_value_cents=int(r["market_value_cents"]),
                cost_basis_cents=r["cost_basis_cents"],
            )
            for r in rows
        ]

    def update_statement_recon(
        self,
        statement_id: str,
        *,
        recon_status: str,
        expected_cents: int | None,
        computed_cents: int | None,
        delta_cents: int | None,
    ) -> StatementRow | None:
        self._conn.execute(
            """
            UPDATE statements
            SET recon_status = ?, recon_expected_cents = ?,
                recon_computed_cents = ?, recon_delta_cents = ?
            WHERE statement_id = ?
            """,
            (recon_status, expected_cents, computed_cents, delta_cents, statement_id),
        )
        return self.get_statement(statement_id)

    # -- Transactions --

    def insert_transaction(self, tx: NewTransaction) -> tuple[TransactionRow | None, bool]:
        """Insert a transaction idempotently via UNIQUE(account_id, dedupe_key).

        Returns (row, inserted) where inserted is False when skipped as a duplicate.
        """
        tx_id = tx.tx_id or new_ulid(self._clock)
        cursor = self._conn.execute(
            """
            INSERT OR IGNORE INTO transactions (
                tx_id, account_id, statement_id, status, tx_date, post_date,
                raw_description, normalized_merchant, amount_cents, fitid,
                dedupe_key, occurrence_index, category_id, direction,
                transfer_status, matched_tx_id, categorization_source,
                needs_review, review_reason, is_reimbursable, note
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tx_id,
                tx.account_id,
                tx.statement_id,
                tx.status,
                tx.tx_date,
                tx.post_date,
                tx.raw_description,
                tx.normalized_merchant,
                tx.amount_cents,
                tx.fitid,
                tx.dedupe_key,
                tx.occurrence_index,
                tx.category_id,
                tx.direction,
                tx.transfer_status,
                tx.matched_tx_id,
                tx.categorization_source,
                1 if tx.needs_review else 0,
                tx.review_reason,
                1 if tx.is_reimbursable else 0,
                tx.note,
            ),
        )
        if cursor.rowcount == 0:
            return None, False
        return self.get_transaction(tx_id), True

    def insert_transactions(self, txs: Sequence[NewTransaction]) -> tuple[int, int]:
        """Bulk insert transactions, returning (inserted_count, duplicate_count)."""
        inserted = 0
        duplicates = 0
        for tx in txs:
            _, was_inserted = self.insert_transaction(tx)
            if was_inserted:
                inserted += 1
            else:
                duplicates += 1
        return inserted, duplicates

    def get_transaction(self, tx_id: str) -> TransactionRow | None:
        row = self._conn.execute("SELECT * FROM transactions WHERE tx_id = ?", (tx_id,)).fetchone()
        return _row_to_transaction(row) if row is not None else None

    def list_transactions(
        self,
        *,
        account_id: str | None = None,
        statement_id: str | None = None,
        category_id: str | None = None,
        needs_review: bool | None = None,
    ) -> list[TransactionRow]:
        clauses: list[str] = []
        params: list[object] = []
        if account_id is not None:
            clauses.append("account_id = ?")
            params.append(account_id)
        if statement_id is not None:
            clauses.append("statement_id = ?")
            params.append(statement_id)
        if category_id is not None:
            clauses.append("category_id = ?")
            params.append(category_id)
        if needs_review is not None:
            clauses.append("needs_review = ?")
            params.append(1 if needs_review else 0)
        sql = "SELECT * FROM transactions"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY post_date DESC, tx_id DESC"
        return [_row_to_transaction(r) for r in self._conn.execute(sql, params).fetchall()]

    def update_transaction_category(
        self,
        tx_id: str,
        *,
        category_id: str,
        source: str,
        needs_review: bool = False,
        review_reason: str | None = None,
    ) -> TransactionRow | None:
        self._conn.execute(
            """
            UPDATE transactions
            SET category_id = ?, categorization_source = ?,
                needs_review = ?, review_reason = ?
            WHERE tx_id = ?
            """,
            (category_id, source, 1 if needs_review else 0, review_reason, tx_id),
        )
        return self.get_transaction(tx_id)

    # -- Categorization Rules --

    def create_rule(self, rule: NewCategorizationRule) -> CategorizationRuleRow:
        rule_id = rule.rule_id or new_ulid(self._clock)
        created_at = utc_ts(self._clock.now())
        self._conn.execute(
            """
            INSERT INTO categorization_rules (
                rule_id, pattern, match_type, category_id, source, priority,
                hit_count, is_active, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, 0, 1, ?)
            """,
            (
                rule_id,
                rule.pattern,
                rule.match_type,
                rule.category_id,
                rule.source,
                rule.priority,
                created_at,
            ),
        )
        row = self._conn.execute(
            "SELECT * FROM categorization_rules WHERE rule_id = ?", (rule_id,)
        ).fetchone()
        assert row is not None  # noqa: S101
        return _row_to_rule(row)

    def list_active_rules(self) -> list[CategorizationRuleRow]:
        rows = self._conn.execute(
            """
            SELECT * FROM categorization_rules
            WHERE is_active = 1
            ORDER BY priority ASC, created_at ASC
            """
        ).fetchall()
        return [_row_to_rule(r) for r in rows]

    def increment_rule_hit(self, rule_id: str) -> None:
        self._conn.execute(
            "UPDATE categorization_rules SET hit_count = hit_count + 1 WHERE rule_id = ?",
            (rule_id,),
        )

    def deactivate_rule(self, rule_id: str) -> None:
        self._conn.execute(
            "UPDATE categorization_rules SET is_active = 0 WHERE rule_id = ?",
            (rule_id,),
        )

    # -- Category Budgets --

    def upsert_budget(
        self,
        category_id: str,
        limit_cents: int,
        *,
        period_kind: str = "month",
    ) -> CategoryBudgetRow:
        self._conn.execute(
            """
            INSERT INTO category_budgets (category_id, period_kind, limit_cents)
            VALUES (?, ?, ?)
            ON CONFLICT(category_id, period_kind) DO UPDATE SET
                limit_cents = excluded.limit_cents
            """,
            (category_id, period_kind, limit_cents),
        )
        budget = self.get_budget(category_id, period_kind=period_kind)
        assert budget is not None  # noqa: S101
        return budget

    def get_budget(
        self, category_id: str, *, period_kind: str = "month"
    ) -> CategoryBudgetRow | None:
        row = self._conn.execute(
            """
            SELECT * FROM category_budgets
            WHERE category_id = ? AND period_kind = ?
            """,
            (category_id, period_kind),
        ).fetchone()
        if row is None:
            return None
        return CategoryBudgetRow(
            budget_id=int(row["budget_id"]),
            category_id=str(row["category_id"]),
            period_kind=str(row["period_kind"]),
            limit_cents=int(row["limit_cents"]),
        )

    def list_budgets(self, *, period_kind: str | None = None) -> list[CategoryBudgetRow]:
        if period_kind is not None:
            rows = self._conn.execute(
                "SELECT * FROM category_budgets WHERE period_kind = ? ORDER BY category_id ASC",
                (period_kind,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM category_budgets ORDER BY category_id ASC"
            ).fetchall()
        return [
            CategoryBudgetRow(
                budget_id=int(r["budget_id"]),
                category_id=str(r["category_id"]),
                period_kind=str(r["period_kind"]),
                limit_cents=int(r["limit_cents"]),
            )
            for r in rows
        ]

    def delete_budget(self, category_id: str, *, period_kind: str = "month") -> bool:
        cursor = self._conn.execute(
            "DELETE FROM category_budgets WHERE category_id = ? AND period_kind = ?",
            (category_id, period_kind),
        )
        return cursor.rowcount > 0

    # -- Audit Events --

    def list_audit_events(self, *, limit: int = 100) -> list[AuditEventRow]:
        rows = self._conn.execute(
            "SELECT * FROM audit_events ORDER BY seq ASC LIMIT ?",
            (limit,),
        ).fetchall()
        return [
            AuditEventRow(
                seq=int(r["seq"]),
                ts=str(r["ts"]),
                event_type=str(r["event_type"]),
                subject_id=str(r["subject_id"]) if r["subject_id"] is not None else None,
                payload_json=str(r["payload_json"]),
                prev_hash=str(r["prev_hash"]),
                entry_hash=str(r["entry_hash"]),
            )
            for r in rows
        ]

    # -- Manual Balances --

    def upsert_manual_balance(
        self,
        item: NewManualBalance,
        *,
        item_id: str | None = None,
    ) -> ManualBalanceRow:
        resolved_id = item_id or new_ulid(self._clock)
        updated_at = utc_ts(self._clock.now())
        self._conn.execute(
            """
            INSERT INTO manual_balances (
                item_id, label, item_class, item_type, balance_cents,
                apr_bps, min_payment_cents, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(item_id) DO UPDATE SET
                label = excluded.label,
                item_class = excluded.item_class,
                item_type = excluded.item_type,
                balance_cents = excluded.balance_cents,
                apr_bps = excluded.apr_bps,
                min_payment_cents = excluded.min_payment_cents,
                updated_at = excluded.updated_at
            """,
            (
                resolved_id,
                item.label,
                item.item_class,
                item.item_type,
                item.balance_cents,
                item.apr_bps,
                item.min_payment_cents,
                updated_at,
            ),
        )
        row = self._conn.execute(
            "SELECT * FROM manual_balances WHERE item_id = ?",
            (resolved_id,),
        ).fetchone()
        assert row is not None  # noqa: S101
        return _row_to_manual_balance(row)

    def list_manual_balances(self) -> list[ManualBalanceRow]:
        rows = self._conn.execute(
            "SELECT * FROM manual_balances ORDER BY item_class ASC, label ASC, item_id ASC"
        ).fetchall()
        return [_row_to_manual_balance(r) for r in rows]

    def unlink_goals_from_manual_item(self, item_id: str) -> int:
        cursor = self._conn.execute(
            "UPDATE goals SET linked_manual_item_id = NULL WHERE linked_manual_item_id = ?",
            (item_id,),
        )
        return cursor.rowcount

    def delete_manual_balance(self, item_id: str) -> bool:
        cursor = self._conn.execute(
            "DELETE FROM manual_balances WHERE item_id = ?",
            (item_id,),
        )
        return cursor.rowcount > 0

    # -- Payroll Profile --

    def get_payroll_profile(self) -> PayrollProfileRow | None:
        row = self._conn.execute("SELECT * FROM payroll_profile WHERE profile_id = 1").fetchone()
        return _row_to_payroll_profile(row) if row is not None else None

    def upsert_payroll_profile(self, profile: UpsertPayrollProfile) -> PayrollProfileRow:
        updated_at = utc_ts(self._clock.now())
        self._conn.execute(
            """
            INSERT INTO payroll_profile (
                profile_id, gross_pay_cents, pre_tax_401k_cents, pre_tax_hsa_cents,
                pre_tax_other_cents, taxes_withheld_cents, cadence, updated_at
            ) VALUES (1, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(profile_id) DO UPDATE SET
                gross_pay_cents = excluded.gross_pay_cents,
                pre_tax_401k_cents = excluded.pre_tax_401k_cents,
                pre_tax_hsa_cents = excluded.pre_tax_hsa_cents,
                pre_tax_other_cents = excluded.pre_tax_other_cents,
                taxes_withheld_cents = excluded.taxes_withheld_cents,
                cadence = excluded.cadence,
                updated_at = excluded.updated_at
            """,
            (
                profile.gross_pay_cents,
                profile.pre_tax_401k_cents,
                profile.pre_tax_hsa_cents,
                profile.pre_tax_other_cents,
                profile.taxes_withheld_cents,
                profile.cadence,
                updated_at,
            ),
        )
        saved = self.get_payroll_profile()
        assert saved is not None  # noqa: S101
        return saved

    # -- People, aliases & account holders --

    def list_people(self) -> list[PersonRow]:
        rows = self._conn.execute(
            "SELECT * FROM people ORDER BY relationship = 'self' DESC, display_name ASC, person_id"
        ).fetchall()
        return [_row_to_person(r) for r in rows]

    def get_person(self, person_id: str) -> PersonRow | None:
        row = self._conn.execute(
            "SELECT * FROM people WHERE person_id = ?", (person_id,)
        ).fetchone()
        return _row_to_person(row) if row is not None else None

    def get_self_person(self) -> PersonRow | None:
        row = self._conn.execute("SELECT * FROM people WHERE relationship = 'self'").fetchone()
        return _row_to_person(row) if row is not None else None

    def create_person(self, person: NewPerson) -> PersonRow:
        person_id = person.person_id or new_ulid(self._clock)
        self._conn.execute(
            """
            INSERT INTO people (person_id, display_name, relationship, include_in_totals, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                person_id,
                person.display_name,
                person.relationship,
                1 if person.include_in_totals else 0,
                utc_ts(self._clock.now()),
            ),
        )
        created = self.get_person(person_id)
        assert created is not None  # noqa: S101
        return created

    def update_person(
        self,
        person_id: str,
        *,
        display_name: str | None = None,
        relationship: str | None = None,
        include_in_totals: bool | None = None,
    ) -> PersonRow | None:
        current = self.get_person(person_id)
        if current is None:
            return None
        self._conn.execute(
            """
            UPDATE people SET display_name = ?, relationship = ?, include_in_totals = ?
            WHERE person_id = ?
            """,
            (
                display_name if display_name is not None else current.display_name,
                relationship if relationship is not None else current.relationship,
                1
                if (
                    include_in_totals
                    if include_in_totals is not None
                    else current.include_in_totals
                )
                else 0,
                person_id,
            ),
        )
        return self.get_person(person_id)

    def add_person_alias(self, alias_norm: str, person_id: str) -> None:
        self._conn.execute(
            """
            INSERT INTO person_aliases (alias_norm, person_id) VALUES (?, ?)
            ON CONFLICT(alias_norm) DO UPDATE SET person_id = excluded.person_id
            """,
            (alias_norm, person_id),
        )

    def find_person_by_alias(self, alias_norm: str) -> PersonRow | None:
        row = self._conn.execute(
            """
            SELECT p.* FROM person_aliases a JOIN people p ON p.person_id = a.person_id
            WHERE a.alias_norm = ?
            """,
            (alias_norm,),
        ).fetchone()
        return _row_to_person(row) if row is not None else None

    def link_account_holder(
        self, account_id: str, person_id: str, *, role: str = "primary"
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO account_holders (account_id, person_id, role) VALUES (?, ?, ?)
            ON CONFLICT(account_id, person_id) DO UPDATE SET role = excluded.role
            """,
            (account_id, person_id, role),
        )

    def list_account_holders(self, *, account_id: str | None = None) -> list[AccountHolderRow]:
        sql = "SELECT * FROM account_holders"
        params: tuple[str, ...] = ()
        if account_id is not None:
            sql += " WHERE account_id = ?"
            params = (account_id,)
        rows = self._conn.execute(sql + " ORDER BY account_id, person_id", params).fetchall()
        return [
            AccountHolderRow(
                account_id=str(r["account_id"]), person_id=str(r["person_id"]), role=str(r["role"])
            )
            for r in rows
        ]

    def list_person_aliases(self) -> list[str]:
        rows = self._conn.execute("SELECT alias_norm FROM person_aliases ORDER BY alias_norm")
        return [str(r["alias_norm"]) for r in rows.fetchall()]

    # -- Holder review (statements parked until an unknown holder is named) --

    def create_holder_review(  # noqa: PLR0913
        self,
        *,
        file_sha256: str,
        account_id: str,
        holder_names_raw: str,
        parsed_statement_json: str,
        statement_id: str | None = None,
        inbox_mode: str | None = None,
    ) -> HolderReviewRow:
        review_id = statement_id or new_ulid(self._clock)
        self._conn.execute(
            """
            INSERT INTO holder_review (
                statement_id, file_sha256, account_id, holder_names_raw,
                parsed_statement_json, created_at, inbox_mode
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                review_id,
                file_sha256,
                account_id,
                holder_names_raw,
                parsed_statement_json,
                utc_ts(self._clock.now()),
                inbox_mode,
            ),
        )
        created = self.get_holder_review(review_id)
        assert created is not None  # noqa: S101
        return created

    def get_holder_review(self, statement_id: str) -> HolderReviewRow | None:
        row = self._conn.execute(
            "SELECT * FROM holder_review WHERE statement_id = ?", (statement_id,)
        ).fetchone()
        return _row_to_holder_review(row) if row is not None else None

    def list_holder_reviews(self, *, file_sha256: str | None = None) -> list[HolderReviewRow]:
        sql = "SELECT * FROM holder_review"
        params: tuple[str, ...] = ()
        if file_sha256 is not None:
            sql += " WHERE file_sha256 = ?"
            params = (file_sha256,)
        rows = self._conn.execute(sql + " ORDER BY created_at, statement_id", params).fetchall()
        return [_row_to_holder_review(r) for r in rows]

    def delete_holder_review(self, statement_id: str) -> bool:
        cursor = self._conn.execute(
            "DELETE FROM holder_review WHERE statement_id = ?", (statement_id,)
        )
        return cursor.rowcount > 0

    # -- Tags --

    def create_tag(self, name: str) -> TagRow:
        tag_id = new_ulid(self._clock)
        self._conn.execute("INSERT INTO tags (tag_id, name) VALUES (?, ?)", (tag_id, name))
        return TagRow(tag_id=tag_id, name=name)

    def list_tags(self) -> list[TagRow]:
        rows = self._conn.execute("SELECT * FROM tags ORDER BY name ASC").fetchall()
        return [TagRow(tag_id=str(r["tag_id"]), name=str(r["name"])) for r in rows]

    def tag_transaction(self, tx_id: str, tag_id: str) -> None:
        self._conn.execute(
            "INSERT OR IGNORE INTO transaction_tags (tx_id, tag_id) VALUES (?, ?)",
            (tx_id, tag_id),
        )

    def untag_transaction(self, tx_id: str, tag_id: str) -> bool:
        cursor = self._conn.execute(
            "DELETE FROM transaction_tags WHERE tx_id = ? AND tag_id = ?", (tx_id, tag_id)
        )
        return cursor.rowcount > 0

    def list_tags_for_transaction(self, tx_id: str) -> list[TagRow]:
        rows = self._conn.execute(
            """
            SELECT t.* FROM transaction_tags tt JOIN tags t ON t.tag_id = tt.tag_id
            WHERE tt.tx_id = ? ORDER BY t.name ASC
            """,
            (tx_id,),
        ).fetchall()
        return [TagRow(tag_id=str(r["tag_id"]), name=str(r["name"])) for r in rows]

    # -- Transaction splits --

    def replace_transaction_splits(
        self, tx_id: str, splits: Sequence[NewTransactionSplit]
    ) -> list[TransactionSplitRow]:
        self._conn.execute("DELETE FROM transaction_splits WHERE tx_id = ?", (tx_id,))
        self._conn.executemany(
            """
            INSERT INTO transaction_splits (split_id, tx_id, category_id, amount_cents, note)
            VALUES (?, ?, ?, ?, ?)
            """,
            [(new_ulid(self._clock), tx_id, s.category_id, s.amount_cents, s.note) for s in splits],
        )
        return self.list_transaction_splits(tx_id)

    def list_all_transaction_splits(self) -> list[TransactionSplitRow]:
        rows = self._conn.execute(
            "SELECT * FROM transaction_splits ORDER BY tx_id, split_id"
        ).fetchall()
        return [_row_to_split(r) for r in rows]

    def list_transaction_splits(self, tx_id: str) -> list[TransactionSplitRow]:
        rows = self._conn.execute(
            "SELECT * FROM transaction_splits WHERE tx_id = ? ORDER BY split_id", (tx_id,)
        ).fetchall()
        return [_row_to_split(r) for r in rows]

    # -- Budget months & settings --

    def upsert_budget_month(
        self, category_id: str, month: str, assigned_cents: int
    ) -> BudgetMonthRow:
        self._conn.execute(
            """
            INSERT INTO budget_months (category_id, month, assigned_cents) VALUES (?, ?, ?)
            ON CONFLICT(category_id, month) DO UPDATE SET assigned_cents = excluded.assigned_cents
            """,
            (category_id, month, assigned_cents),
        )
        saved = self.get_budget_month(category_id, month)
        assert saved is not None  # noqa: S101
        return saved

    def get_budget_month(self, category_id: str, month: str) -> BudgetMonthRow | None:
        row = self._conn.execute(
            "SELECT * FROM budget_months WHERE category_id = ? AND month = ?",
            (category_id, month),
        ).fetchone()
        if row is None:
            return None
        return BudgetMonthRow(
            category_id=str(row["category_id"]),
            month=str(row["month"]),
            assigned_cents=int(row["assigned_cents"]),
        )

    def list_budget_months(self, month: str) -> list[BudgetMonthRow]:
        rows = self._conn.execute(
            "SELECT * FROM budget_months WHERE month = ? ORDER BY category_id", (month,)
        ).fetchall()
        return [
            BudgetMonthRow(
                category_id=str(r["category_id"]),
                month=str(r["month"]),
                assigned_cents=int(r["assigned_cents"]),
            )
            for r in rows
        ]

    def get_setting(self, key: str) -> str | None:
        row = self._conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row is not None else None

    def set_setting(self, key: str, value: str) -> None:
        self._conn.execute(
            """
            INSERT INTO settings (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, value),
        )

    # -- Goals --

    def create_goal(self, goal: NewGoal) -> GoalRow:
        goal_id = goal.goal_id or new_ulid(self._clock)
        self._conn.execute(
            """
            INSERT INTO goals (
                goal_id, name, kind, target_cents, target_date, linked_account_id,
                linked_manual_item_id, monthly_contribution_cents, archived, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (
                goal_id,
                goal.name,
                goal.kind,
                goal.target_cents,
                goal.target_date,
                goal.linked_account_id,
                goal.linked_manual_item_id,
                goal.monthly_contribution_cents,
                utc_ts(self._clock.now()),
            ),
        )
        created = self.get_goal(goal_id)
        assert created is not None  # noqa: S101
        return created

    def get_goal(self, goal_id: str) -> GoalRow | None:
        row = self._conn.execute("SELECT * FROM goals WHERE goal_id = ?", (goal_id,)).fetchone()
        return _row_to_goal(row) if row is not None else None

    def list_goals(self, *, include_archived: bool = False) -> list[GoalRow]:
        sql = "SELECT * FROM goals"
        if not include_archived:
            sql += " WHERE archived = 0"
        rows = self._conn.execute(sql + " ORDER BY created_at ASC, goal_id ASC").fetchall()
        return [_row_to_goal(r) for r in rows]

    def update_goal(self, goal_id: str, goal: NewGoal) -> GoalRow | None:
        cursor = self._conn.execute(
            """
            UPDATE goals SET
                name = ?, kind = ?, target_cents = ?, target_date = ?, linked_account_id = ?,
                linked_manual_item_id = ?, monthly_contribution_cents = ?
            WHERE goal_id = ?
            """,
            (
                goal.name,
                goal.kind,
                goal.target_cents,
                goal.target_date,
                goal.linked_account_id,
                goal.linked_manual_item_id,
                goal.monthly_contribution_cents,
                goal_id,
            ),
        )
        return self.get_goal(goal_id) if cursor.rowcount > 0 else None

    def archive_goal(self, goal_id: str) -> bool:
        cursor = self._conn.execute(
            "UPDATE goals SET archived = 1 WHERE goal_id = ? AND archived = 0", (goal_id,)
        )
        return cursor.rowcount > 0

    def upsert_goal_contribution(self, goal_id: str, month: str, amount_cents: int) -> None:
        self._conn.execute(
            """
            INSERT INTO goal_contributions (goal_id, month, amount_cents) VALUES (?, ?, ?)
            ON CONFLICT(goal_id, month) DO UPDATE SET amount_cents = excluded.amount_cents
            """,
            (goal_id, month, amount_cents),
        )

    def list_goal_contributions(self, goal_id: str) -> list[GoalContributionRow]:
        rows = self._conn.execute(
            "SELECT * FROM goal_contributions WHERE goal_id = ? ORDER BY month ASC", (goal_id,)
        ).fetchall()
        return [
            GoalContributionRow(
                goal_id=str(r["goal_id"]),
                month=str(r["month"]),
                amount_cents=int(r["amount_cents"]),
            )
            for r in rows
        ]

    # -- Alerts & alert rules --

    def insert_alert_if_new(self, alert: NewAlert) -> AlertRow | None:
        alert_id = new_ulid(self._clock)
        cursor = self._conn.execute(
            """
            INSERT INTO alerts (alert_id, kind, severity, ref_id, dedupe_key, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(dedupe_key) DO NOTHING
            """,
            (
                alert_id,
                alert.kind,
                alert.severity,
                alert.ref_id,
                alert.dedupe_key,
                utc_ts(self._clock.now()),
            ),
        )
        if cursor.rowcount == 0:
            return None
        row = self._conn.execute("SELECT * FROM alerts WHERE alert_id = ?", (alert_id,)).fetchone()
        assert row is not None  # noqa: S101
        return _row_to_alert(row)

    def list_unread_alerts(self) -> list[AlertRow]:
        rows = self._conn.execute(
            """
            SELECT * FROM alerts WHERE read_at IS NULL AND dismissed_at IS NULL
            ORDER BY created_at DESC, alert_id DESC
            """
        ).fetchall()
        return [_row_to_alert(r) for r in rows]

    def mark_alert_read(self, alert_id: str) -> bool:
        cursor = self._conn.execute(
            "UPDATE alerts SET read_at = ? WHERE alert_id = ? AND read_at IS NULL",
            (utc_ts(self._clock.now()), alert_id),
        )
        return cursor.rowcount > 0

    def dismiss_alert(self, alert_id: str) -> bool:
        cursor = self._conn.execute(
            "UPDATE alerts SET dismissed_at = ? WHERE alert_id = ? AND dismissed_at IS NULL",
            (utc_ts(self._clock.now()), alert_id),
        )
        return cursor.rowcount > 0

    def get_alert_rule(self, kind: str) -> AlertRuleRow | None:
        row = self._conn.execute("SELECT * FROM alert_rules WHERE kind = ?", (kind,)).fetchone()
        if row is None:
            return None
        threshold = row["threshold_cents"]
        return AlertRuleRow(
            kind=str(row["kind"]),
            enabled=bool(row["enabled"]),
            threshold_cents=int(threshold) if threshold is not None else None,
        )

    def set_alert_rule(
        self, kind: str, *, enabled: bool, threshold_cents: int | None = None
    ) -> AlertRuleRow:
        self._conn.execute(
            """
            INSERT INTO alert_rules (kind, enabled, threshold_cents) VALUES (?, ?, ?)
            ON CONFLICT(kind) DO UPDATE SET
                enabled = excluded.enabled,
                threshold_cents = excluded.threshold_cents
            """,
            (kind, 1 if enabled else 0, threshold_cents),
        )
        saved = self.get_alert_rule(kind)
        assert saved is not None  # noqa: S101
        return saved
