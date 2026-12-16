"""FastAPI local HTTP server for Paydar vault management, inbox ingestion, and dashboard."""

from __future__ import annotations

import base64
import binascii
import dataclasses
import logging
import os
import secrets
import sqlite3
import threading
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from paydar_contracts.folder import PaydarPaths
from paydar_contracts.parse import AccountType, InboxMode
from pydantic import BaseModel, ConfigDict, Field

from paydar.advisor.engine import compute_financial_health
from paydar.advisor.local_llm import OllamaClient, ask_paydar
from paydar.advisor.planner import (
    DebtInput,
    compare_debt_strategies,
    compute_net_worth,
    compute_subscriptions_audit,
    get_budgets_report,
    upsert_budget,
)
from paydar.advisor.privacy import CoarsenMode, build_outbound_payload
from paydar.advisor.transactions import (
    export_transactions_csv,
    query_transactions,
    update_transaction,
)
from paydar.api.routes_inbox import build_inbox_router
from paydar.api.routes_money import build_money_router
from paydar.api.routes_people import build_people_router
from paydar.api.routes_planning import build_planning_router
from paydar.categorize.rules import apply_correction_and_learn, reapply_categorization
from paydar.crypto.envelope import InvalidPassphrase, KdfParams
from paydar.crypto.lockstate import VaultLocked
from paydar.crypto.throttle import UnlockThrottled
from paydar.ingest.absorb import scan_and_import_inbox
from paydar.ingest.accounts import AccountTypeChangeError, change_account_type, new_account_for
from paydar.ingest.watcher import InboxWatcher
from paydar.insights.alerts import refresh_alerts
from paydar.insights.investments import latest_investments
from paydar.insights.safe_to_spend import compute_dashboard_insights
from paydar.insights.trends import cash_flow_history, net_worth_history
from paydar.ledger.models import AccountClass
from paydar.ledger.money import user_cents
from paydar.logs import log_event
from paydar.ops.backup import create_backup
from paydar.ops.data_check import run_data_check
from paydar.ops.data_check import summary_lines as data_check_lines
from paydar.ops.doctor import run_doctor
from paydar.ops.month_grid import GridError
from paydar.ops.savetrack import build_savetrack, remember_template, remembered_template
from paydar.store.repos import (
    NewManualBalance,
    Repos,
    UpsertPayrollProfile,
)
from paydar.store.vault import Vault

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_DEFAULT_PROFILES_DIR = Path(__file__).resolve().parents[4] / "parser" / "profiles"
_ALLOWED_UPLOAD_EXTENSIONS = frozenset({".pdf", ".csv", ".ofx", ".qfx", ".qbo"})
_MAX_UPLOAD_BYTES = 25 * 1024 * 1024
_YEAR_MONTH_LEN = 7
_RECENT_TX_LIMIT = 50
_CSP_HEADER = "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'"
# DNS-rebinding guard: only loopback names may address the server, whatever the port.
_LOOPBACK_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "[::1]"})
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_CROSS_SITE_FETCH = frozenset({"cross-site", "same-site"})

_LOG = logging.getLogger("paydar.api")


def _hostname(host_header: str) -> str:
    """Strip the port from a Host/Origin authority (`[::1]:3000` -> `[::1]`)."""
    host = host_header.strip().lower()
    if host.startswith("["):
        return host[: host.find("]") + 1] if "]" in host else host
    return host.split(":", 1)[0]


def _request_is_trusted(request: Request) -> bool:
    host = request.headers.get("host", "").strip().lower()
    if _hostname(host) not in _LOOPBACK_HOSTNAMES:
        return False
    if request.method in _SAFE_METHODS:
        return True
    if request.headers.get("sec-fetch-site", "") in _CROSS_SITE_FETCH:
        return False
    origin = request.headers.get("origin")
    if origin is None or origin == "null":
        return origin is None
    # Same-origin only: scheme-less Origin authority must equal Host exactly (port included).
    return origin.split("://", 1)[-1].strip().lower() == host


class _StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PassphraseBody(_StrictBody):
    passphrase: str = Field(min_length=1)


class InitBody(_StrictBody):
    # Argon2id cannot save a trivial passphrase; enforce a floor at vault creation only.
    passphrase: str = Field(min_length=12)


class CategorizeBody(_StrictBody):
    category_id: str = Field(min_length=1)
    create_rule: bool = True


class CreateAccountBody(_StrictBody):
    display_label: str = Field(min_length=1, max_length=120)
    institution_key: str = Field(min_length=1, max_length=80)
    account_type: AccountType
    last4: str | None = Field(default=None, pattern=r"^\d{4}$")


class AccountTypeBody(_StrictBody):
    account_type: AccountType


class InboxScanBody(_StrictBody):
    mode: InboxMode = "retain"
    auto_create_accounts: bool = True


class SaveTrackTemplateBody(_StrictBody):
    template_path: str = Field(min_length=1, max_length=1024)


class UploadStatementBody(_StrictBody):
    filename: str = Field(min_length=1, max_length=255)
    # base64 of _MAX_UPLOAD_BYTES plus slack: reject before decoding (memory exhaustion).
    content_b64: str = Field(min_length=1, max_length=(_MAX_UPLOAD_BYTES * 4) // 3 + 4)


class AdvisorPreviewBody(_StrictBody):
    question: str = Field(default="", max_length=400)
    mode: CoarsenMode = "bucket_100_usd"
    blocklist_terms: list[str] = Field(default_factory=list)


class AdvisorApproveBody(_StrictBody):
    payload_sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")


class BudgetUpsertBody(_StrictBody):
    category_id: str = Field(min_length=1)
    limit_cents: int = Field(gt=0)
    period_kind: Literal["month", "pay_period"] = "month"


class DebtInputBody(_StrictBody):
    name: str = Field(min_length=1, max_length=120)
    balance_cents: int = Field(gt=0)
    apr_bps: int = Field(ge=0, le=100_000)
    min_payment_cents: int = Field(ge=0)


class DebtPlanBody(_StrictBody):
    debts: list[DebtInputBody]
    extra_monthly_cents: int = Field(ge=0, default=0)


class ChatTurnBody(_StrictBody):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=2000)


class AskBody(_StrictBody):
    question: str = Field(min_length=1, max_length=400)
    use_ollama: bool = True
    model: str | None = Field(default=None, min_length=1, max_length=120)
    history: list[ChatTurnBody] = Field(default_factory=list, max_length=12)


class UpdateTransactionBody(_StrictBody):
    category_id: str | None = None
    note: str | None = None
    is_reimbursable: bool | None = None
    create_rule: bool = False


class ExportTransactionsBody(_StrictBody):
    q: str = ""
    account_id: str | None = None
    category_id: str | None = None
    period: str | None = None
    direction: str | None = None


class ManualBalanceBody(_StrictBody):
    label: str = Field(min_length=1, max_length=120)
    item_class: Literal["asset", "liability"]
    item_type: str = Field(min_length=1, max_length=60)
    balance_cents: int = Field(ge=0)
    apr_bps: int = Field(ge=0, le=100_000, default=0)
    min_payment_cents: int = Field(ge=0, default=0)


class PayrollProfileBody(_StrictBody):
    gross_pay_cents: int = Field(gt=0)
    pre_tax_401k_cents: int = Field(ge=0, default=0)
    pre_tax_hsa_cents: int = Field(ge=0, default=0)
    pre_tax_other_cents: int = Field(ge=0, default=0)
    taxes_withheld_cents: int = Field(ge=0, default=0)
    cadence: Literal["weekly", "biweekly", "semimonthly", "monthly"] = "biweekly"


class _AppState:
    def __init__(self, paths: PaydarPaths) -> None:
        self.paths = paths
        self.vault: Vault | None = None

    def is_initialized(self) -> bool:
        return self.paths.keyfile_path.exists()

    def ensure_vault(self) -> Vault:
        if self.vault is None:
            self.vault = Vault.open(self.paths)
        return self.vault

    def require_unlocked(self) -> Vault:
        if self.vault is None or not self.vault.is_unlocked:
            raise HTTPException(status_code=423, detail="Vault is locked")
        return self.vault


def _count_inbox_files(inbox: Path, *, skip_suffix: str | None = None) -> int:
    if not inbox.exists():
        return 0
    return sum(
        1
        for p in inbox.rglob("*")
        if p.is_file()
        and not any(part.startswith(".") for part in p.relative_to(inbox).parts)
        and not (skip_suffix and p.name.endswith(skip_suffix))
    )


def _validate_upload_filename(filename: str) -> str:
    name = filename.strip()
    if (
        not name
        or "/" in name
        or "\\" in name
        or ".." in name
        or name.startswith(".")
        or Path(name).name != name
    ):
        raise HTTPException(status_code=400, detail="Invalid filename")
    if Path(name).suffix.lower() not in _ALLOWED_UPLOAD_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail="Unsupported file extension; allowed: .pdf, .csv, .ofx, .qfx, .qbo",
        )
    return name


def _write_inbox_atomic(inbox: Path, filename: str, raw: bytes) -> str:
    inbox.mkdir(parents=True, exist_ok=True)
    stem = Path(filename).stem
    suffix = Path(filename).suffix
    tmp_path = inbox / f".{stem}.{secrets.token_hex(6)}.tmp"
    fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)

        counter = 0
        while True:
            candidate_name = filename if counter == 0 else f"{stem}_{counter}{suffix}"
            target = inbox / candidate_name
            try:
                os.link(tmp_path, target)
            except FileExistsError:
                counter += 1
                continue
            tmp_path.unlink(missing_ok=True)
            return candidate_name
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def create_app(  # noqa: PLR0915
    paths: PaydarPaths,
    *,
    profiles_dir: Path | None = None,
    kdf: KdfParams | None = None,
    watch_seconds: float = 0,
) -> FastAPI:
    """Create the local-only FastAPI application bound to a PaydarPaths root.

    With ``watch_seconds`` > 0 the app carries an Inbox watcher (``app.state.inbox_watcher``)
    for the caller to start: it scans new files while the vault is unlocked.
    """
    app = FastAPI(title="Paydar Vault API", docs_url=None, redoc_url=None, openapi_url=None)
    state = _AppState(paths)
    api = APIRouter()
    resolved_profiles_dir = profiles_dir if profiles_dir is not None else _DEFAULT_PROFILES_DIR

    @app.middleware("http")
    async def _security_headers(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        if not _request_is_trusted(request):
            response: Response = JSONResponse(
                status_code=403, content={"detail": "Untrusted host or origin"}
            )
        else:
            response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = _CSP_HEADER
        return response

    @app.get("/", response_model=None, include_in_schema=False)
    def serve_index() -> Response:
        index_path = _STATIC_DIR / "index.html"
        if not index_path.is_file():
            raise HTTPException(status_code=404, detail="UI not installed")
        return FileResponse(index_path)

    @app.get("/static/{filename:path}", response_model=None, include_in_schema=False)
    def serve_static(filename: str) -> Response:
        static_root = _STATIC_DIR.resolve()
        candidate = (static_root / filename).resolve()
        if static_root not in candidate.parents or not candidate.is_file():
            raise HTTPException(status_code=404, detail="Static asset not found")
        return FileResponse(candidate)

    @api.get("/status")
    def get_status() -> dict[str, Any]:
        initialized = state.is_initialized()
        unlocked = bool(state.vault is not None and state.vault.is_unlocked)
        status: dict[str, Any] = {
            "initialized": initialized,
            "unlocked": unlocked,
            "inbox_count": _count_inbox_files(paths.inbox),
        }
        if unlocked:
            status["paydar_home"] = str(paths.root)
            status["needs_attention_count"] = _count_inbox_files(
                paths.needs_attention, skip_suffix=".README.txt"
            )
        return status

    @api.post("/init")
    def post_init(body: InitBody) -> dict[str, Any]:
        if state.is_initialized():
            raise HTTPException(status_code=409, detail="Vault is already initialized")
        vault, recovery_key = Vault.init_new(paths, body.passphrase, kdf=kdf)
        state.vault = vault
        return {"initialized": True, "recovery_key": recovery_key}

    @api.post("/unlock")
    def post_unlock(body: PassphraseBody) -> dict[str, Any]:
        if not state.is_initialized():
            raise HTTPException(status_code=400, detail="Vault is not initialized")
        vault = state.ensure_vault()
        try:
            report = vault.unlock(body.passphrase)
        except InvalidPassphrase as exc:
            raise HTTPException(status_code=401, detail="Invalid passphrase") from exc
        except UnlockThrottled as exc:
            raise HTTPException(
                status_code=429,
                detail="Too many failed unlock attempts",
                headers={"Retry-After": str(exc.retry_after_seconds)},
            ) from exc
        refresh_alerts(vault, datetime.now(UTC).date())
        return {"unlocked": True, "report": report.model_dump()}

    @api.post("/lock")
    def post_lock() -> dict[str, Any]:
        if state.vault is not None:
            state.vault.lock()
        return {"unlocked": False}

    @api.get("/dashboard")
    def get_dashboard(period: str = "30d") -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            report = compute_dashboard_insights(vault, period=period)
            with vault.read() as conn:
                repos = Repos(conn)
                categories = repos.list_categories(active_only=True)
                accounts = repos.list_accounts(active_only=True)
                statements = repos.list_statements()
                transactions = repos.list_transactions()
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc

        cat_names = {c.category_id: c.name for c in categories}
        account_labels = {a.account_id: a.display_label for a in accounts}
        balance_by_account = {b.account_id: b.balance_cents for b in report.account_balances}
        unique_months = sorted(
            {
                t.tx_date[:_YEAR_MONTH_LEN]
                for t in transactions
                if len(t.tx_date) >= _YEAR_MONTH_LEN
            },
            reverse=True,
        )
        available_periods = ["30d", "all", *unique_months]
        recent_txs = sorted(
            transactions,
            key=lambda t: (t.tx_date, t.post_date, t.tx_id),
            reverse=True,
        )[:_RECENT_TX_LIMIT]
        return {
            "active_period": period,
            "available_periods": available_periods,
            "safe_to_spend_cents": report.safe_to_spend_cents,
            "liquid_balance_cents": report.liquid_balance_cents,
            "upcoming_bills_cents": report.upcoming_bills_cents,
            "provisional": report.provisional,
            "as_of": report.as_of,
            "income_cents": report.income_cents,
            "net_spend_cents": report.net_spend_cents,
            "files_count": report.breakdown.files_count,
            "cashflow_breakdown": {
                "salary_cents": report.breakdown.salary_cents,
                "other_income_cents": report.breakdown.other_income_cents,
                "expenses_cents": report.breakdown.expenses_cents,
                "p2p_net_cents": report.breakdown.p2p_net_cents,
                "net_cash_flow_cents": report.breakdown.net_cash_flow_cents,
                "transfers_excluded_cents": report.breakdown.transfers_excluded_cents,
            },
            "by_category": [
                {
                    "category_id": c.category_id,
                    "category_name": cat_names.get(c.category_id, c.category_id),
                    "group_key": c.group_key,
                    "net_spend_cents": c.net_spend_cents,
                }
                for c in report.by_category
            ],
            "account_balances": [
                {
                    "account_id": b.account_id,
                    "display_label": b.display_label,
                    "account_type": b.account_type,
                    "account_class": b.account_class,
                    "balance_cents": b.balance_cents,
                    "as_of": b.as_of,
                }
                for b in report.account_balances
            ],
            "accounts": [
                {
                    "account_id": a.account_id,
                    "display_label": a.display_label,
                    "institution_key": a.institution_key,
                    "account_class": a.account_class,
                    "account_type": a.account_type,
                    "last4": a.last4,
                    "include_in_sts": a.include_in_sts,
                    "balance_cents": balance_by_account.get(a.account_id),
                }
                for a in accounts
            ],
            "statements": [
                {
                    "statement_id": s.statement_id,
                    "account_id": s.account_id,
                    "account_label": account_labels.get(s.account_id, s.account_id),
                    "period_start": s.period_start,
                    "period_end": s.period_end,
                    "recon_status": s.recon_status,
                    "recon_delta_cents": s.recon_delta_cents,
                    "closing_balance_cents": s.closing_balance_cents,
                }
                for s in statements
            ],
            "recent_transactions": [
                {
                    "tx_id": t.tx_id,
                    "account_id": t.account_id,
                    "account_label": account_labels.get(t.account_id, t.account_id),
                    "tx_date": t.tx_date,
                    "post_date": t.post_date,
                    "raw_description": t.raw_description,
                    "normalized_merchant": t.normalized_merchant,
                    "amount_cents": t.amount_cents,
                    "user_amount_cents": user_cents(
                        AccountClass(
                            next(
                                (a.account_class for a in accounts if a.account_id == t.account_id),
                                "asset",
                            )
                        ),
                        t.amount_cents,
                    ),
                    "category_id": t.category_id,
                    "direction": t.direction,
                    "needs_review": t.needs_review,
                    "review_reason": t.review_reason,
                }
                for t in recent_txs
            ],
            "categories": [
                {
                    "category_id": c.category_id,
                    "name": c.name,
                    "group_key": c.group_key,
                }
                for c in categories
                if not c.is_container
            ],
        }

    @api.get("/review")
    def get_review() -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            with vault.read() as conn:
                repos = Repos(conn)
                txs = repos.list_transactions(needs_review=True)
                categories = repos.list_categories(active_only=True)
                accounts = repos.list_accounts(active_only=False)
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc

        acct_by_id = {a.account_id: a for a in accounts}
        return {
            "count": len(txs),
            "items": [
                {
                    "tx_id": t.tx_id,
                    "account_id": t.account_id,
                    "account_label": (
                        acct_by_id[t.account_id].display_label
                        if t.account_id in acct_by_id
                        else t.account_id
                    ),
                    "tx_date": t.tx_date,
                    "post_date": t.post_date,
                    "raw_description": t.raw_description,
                    "normalized_merchant": t.normalized_merchant,
                    "amount_cents": t.amount_cents,
                    "user_amount_cents": user_cents(
                        AccountClass(
                            acct_by_id[t.account_id].account_class
                            if t.account_id in acct_by_id
                            else "asset"
                        ),
                        t.amount_cents,
                    ),
                    "category_id": t.category_id,
                    "direction": t.direction,
                    "review_reason": t.review_reason,
                }
                for t in txs
            ],
            "categories": [
                {
                    "category_id": c.category_id,
                    "name": c.name,
                    "group_key": c.group_key,
                }
                for c in categories
                if not c.is_container
            ],
        }

    @api.post("/review/{tx_id}/categorize")
    def post_categorize(tx_id: str, body: CategorizeBody) -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            rule_created, retroactive_count = apply_correction_and_learn(
                vault,
                tx_id,
                body.category_id,
                create_rule=body.create_rule,
            )
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return {
            "tx_id": tx_id,
            "category_id": body.category_id,
            "rule_created": rule_created,
            "retroactive_count": retroactive_count,
        }

    @api.post("/rules/reapply")
    def post_reapply_rules() -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            result = reapply_categorization(vault)
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc
        return dict(result)

    @api.post("/accounts")
    def post_accounts(body: CreateAccountBody) -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            with vault.write() as conn:
                repos = Repos(conn)
                acct = repos.create_account(
                    new_account_for(
                        body.display_label, body.institution_key, body.account_type, body.last4
                    )
                )
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc

        return {
            "account_id": acct.account_id,
            "display_label": acct.display_label,
            "institution_key": acct.institution_key,
            "account_class": acct.account_class,
            "account_type": acct.account_type,
            "last4": acct.last4,
            "include_in_sts": acct.include_in_sts,
        }

    @api.patch("/accounts/{account_id}")
    def patch_account(account_id: str, body: AccountTypeBody) -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            with vault.write() as conn:
                acct = change_account_type(Repos(conn), account_id, body.account_type)
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc
        except AccountTypeChangeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if acct is None:
            raise HTTPException(status_code=404, detail="No such account")
        return {
            "account_id": acct.account_id,
            "display_label": acct.display_label,
            "account_class": acct.account_class,
            "account_type": acct.account_type,
        }

    scan_lock = threading.Lock()

    def run_scan(vault: Vault, mode: InboxMode, auto_create_accounts: bool) -> dict[str, Any]:
        """One Inbox scan at a time, whether from the button or the watcher."""
        with scan_lock:
            outcomes = scan_and_import_inbox(
                vault,
                paths,
                profiles_dir=resolved_profiles_dir,
                mode=mode,
                auto_create_account=auto_create_accounts,
            )
            # Rules learned since older rows were imported apply to them too.
            reapply_categorization(vault)
            refresh_alerts(vault, datetime.now(UTC).date())
            # Every scan that brings data in is checked, so a wrong number never goes
            # unnoticed. The import is already saved: a failing check must not fail the scan.
            check = None
            if outcomes:
                try:
                    check = run_data_check(vault)
                except Exception:
                    log_event(_LOG, "data_check_failed", level="error")
            with vault.read() as conn:
                repos = Repos(conn)
                logs = {o.file_sha256: repos.get_ingestion_log(o.file_sha256) for o in outcomes}
        return {
            "files_processed": len(outcomes),
            "rows_inserted": sum(o.rows_inserted for o in outcomes),
            "outcomes": [
                {
                    **o.model_dump(),
                    "filename": log.source_name_hint if (log := logs[o.file_sha256]) else None,
                }
                for o in outcomes
            ],
            "data_check": (
                {"status": check.status, "counts": check.counts()} if check is not None else None
            ),
        }

    @api.post("/inbox/scan")
    def post_inbox_scan(body: InboxScanBody) -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            return run_scan(vault, body.mode, body.auto_create_accounts)
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc

    if watch_seconds > 0:

        def watched_scan() -> None:
            vault = state.vault
            if vault is not None and vault.is_unlocked:
                result = run_scan(vault, "retain", auto_create_accounts=True)
                log_event(_LOG, "inbox_auto_scan", files=result["files_processed"])

        app.state.inbox_watcher = InboxWatcher(
            paths.inbox,
            interval_s=watch_seconds,
            ready=lambda: state.vault is not None and state.vault.is_unlocked,
            scan=watched_scan,
        )

    @api.get("/trends", responses={423: {"description": "Vault is locked"}})
    def get_trends(months: int = Query(default=12, ge=1, le=36)) -> dict[str, Any]:
        vault = state.require_unlocked()
        return {
            "net_worth": [dataclasses.asdict(p) for p in net_worth_history(vault, months=months)],
            "cash_flow": [dataclasses.asdict(p) for p in cash_flow_history(vault, months=months)],
        }

    @api.get("/investments", responses={423: {"description": "Vault is locked"}})
    def get_investments() -> dict[str, Any]:
        accounts = latest_investments(state.require_unlocked())
        return {
            "total_cents": sum(a.value_cents for a in accounts),
            "accounts": [dataclasses.asdict(a) for a in accounts],
        }

    @api.get("/savetrack", responses={423: {"description": "Vault is locked"}})
    def get_savetrack() -> dict[str, Any]:
        template = remembered_template(state.require_unlocked())
        return {"template_name": template.name if template is not None else None}

    @api.put(
        "/savetrack",
        responses={400: {"description": "Not a usable template"}, 423: {"description": "Locked"}},
    )
    def put_savetrack(body: SaveTrackTemplateBody) -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            template = remember_template(vault, Path(body.template_path))
        except GridError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"template_name": template.name}

    @api.post(
        "/savetrack",
        responses={409: {"description": "No template set yet"}, 423: {"description": "Locked"}},
    )
    def post_savetrack() -> dict[str, Any]:
        vault = state.require_unlocked()
        template = remembered_template(vault)
        if template is None or not template.is_file():
            raise HTTPException(status_code=409, detail="Set the SaveTrack template first")
        try:
            result = build_savetrack(vault, template)
        except GridError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "filename": result.path.name,
            "accounts_by_row": result.accounts_by_row,
            "months_filled": result.months_filled,
            "accounts_not_placed": result.accounts_not_placed,
            "values_from_failed_math": result.values_from_failed_math,
        }

    @api.get("/data-check", responses={423: {"description": "Vault is locked"}})
    def get_data_check() -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            report = run_data_check(vault)
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc
        # Sample transactions stay in the private CLI report, not on every page load.
        return {
            "status": report.status,
            "counts": report.counts(),
            "summary": data_check_lines(report),
            "as_of": report.as_of,
            "total_assets_cents": report.total_assets_cents,
            "total_liabilities_cents": report.total_liabilities_cents,
            "net_worth_cents": report.net_worth_cents,
            "accounts": [
                {**dataclasses.asdict(a), "gaps": [{"from": f, "to": t} for f, t in a.gaps]}
                for a in report.accounts
            ],
            "twins": [{"a": a, "b": b, "shared_rows": n} for a, b, n in report.twins],
        }

    @api.post("/inbox/upload")
    def post_inbox_upload(body: UploadStatementBody) -> dict[str, Any]:
        state.require_unlocked()
        safe_base = _validate_upload_filename(body.filename)
        try:
            raw = base64.b64decode(body.content_b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise HTTPException(status_code=400, detail="Invalid base64 content") from exc
        if len(raw) > _MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="File exceeds 25 MB limit")
        if not raw:
            raise HTTPException(status_code=400, detail="Uploaded file is empty")
        saved_name = _write_inbox_atomic(paths.inbox, safe_base, raw)
        return {
            "saved_name": saved_name,
            "size_bytes": len(raw),
            "inbox_count": _count_inbox_files(paths.inbox),
        }

    @api.get("/advisor/health")
    def get_advisor_health() -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            report = compute_financial_health(vault)
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc

        return {
            "as_of": report.as_of,
            "health_score": report.health_score,
            "income_cents": report.income_cents,
            "needs_cents": report.needs_cents,
            "wants_cents": report.wants_cents,
            "savings_cents": report.savings_cents,
            "debt_cents": report.debt_cents,
            "fees_interest_cents": report.fees_interest_cents,
            "needs_pct": report.needs_pct,
            "wants_pct": report.wants_pct,
            "savings_pct": report.savings_pct,
            "debt_pct": report.debt_pct,
            "liquid_balance_cents": report.liquid_balance_cents,
            "emergency_runway_months": report.emergency_runway_months,
            "pretax_savings_monthly_cents": report.pretax_savings_monthly_cents,
            "true_savings_rate_pct": report.true_savings_rate_pct,
            "recommendations": [
                {
                    "code": rec.code,
                    "severity": rec.severity,
                    "title": rec.title,
                    "detail": rec.detail,
                    "impact_cents": rec.impact_cents,
                }
                for rec in report.recommendations
            ],
            "tier1_research_topics": [
                {
                    "topic_id": topic.topic_id,
                    "title": topic.title,
                    "anonymous_query": topic.anonymous_query,
                    "why_relevant": topic.why_relevant,
                }
                for topic in report.tier1_research_topics
            ],
        }

    @api.post("/advisor/preview")
    def post_advisor_preview(body: AdvisorPreviewBody) -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            payload, check = build_outbound_payload(
                vault,
                question=body.question,
                mode=body.mode,
                blocklist_terms=body.blocklist_terms,
            )
            event_type = "outbound_preview" if check.passed else "outbound_blocked"
            with vault.write() as conn:
                vault.append_audit(
                    conn,
                    event_type,
                    payload={
                        "payload_sha256": check.payload_sha256,
                        "passed": check.passed,
                        "violation_count": len(check.violations),
                    },
                )
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc

        return {
            "passed": check.passed,
            "payload_sha256": check.payload_sha256,
            "violations": [{"rule": v.rule, "detail": v.detail} for v in check.violations],
            "payload": payload.model_dump(),
        }

    @api.post("/advisor/approve")
    def post_advisor_approve(body: AdvisorApproveBody) -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            with vault.write() as conn:
                vault.append_audit(
                    conn,
                    "outbound_approved",
                    payload={"payload_sha256": body.payload_sha256},
                )
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc

        return {"approved": True, "payload_sha256": body.payload_sha256}

    @api.get("/advisor/net-worth")
    def get_advisor_net_worth() -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            report = compute_net_worth(vault)
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc

        return {
            "as_of": report.as_of,
            "total_assets_cents": report.total_assets_cents,
            "total_liabilities_cents": report.total_liabilities_cents,
            "net_worth_cents": report.net_worth_cents,
            "accounts": [dataclasses.asdict(a) for a in report.accounts],
        }

    @api.get("/advisor/manual-balances")
    def get_advisor_manual_balances() -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            with vault.read() as conn:
                items = Repos(conn).list_manual_balances()
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc

        return {"items": [dataclasses.asdict(item) for item in items]}

    @api.post("/advisor/manual-balances")
    def post_advisor_manual_balances(body: ManualBalanceBody) -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            with vault.write() as conn:
                saved = Repos(conn).upsert_manual_balance(
                    NewManualBalance(
                        label=body.label,
                        item_class=body.item_class,
                        item_type=body.item_type,
                        balance_cents=body.balance_cents,
                        apr_bps=body.apr_bps,
                        min_payment_cents=body.min_payment_cents,
                    )
                )
                vault.append_audit(
                    conn,
                    "manual_balance_saved",
                    subject_id=saved.item_id,
                    payload={
                        "item_class": saved.item_class,
                        "item_type": saved.item_type,
                        "balance_cents": saved.balance_cents,
                    },
                )
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc

        return dataclasses.asdict(saved)

    @api.delete("/advisor/manual-balances/{item_id}")
    def delete_advisor_manual_balance(item_id: str) -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            with vault.write() as conn:
                repos = Repos(conn)
                repos.unlink_goals_from_manual_item(item_id)
                deleted = repos.delete_manual_balance(item_id)
                if not deleted:
                    raise HTTPException(status_code=404, detail="Manual balance item not found")
                vault.append_audit(
                    conn,
                    "manual_balance_deleted",
                    subject_id=item_id,
                    payload={"item_id": item_id},
                )
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="Manual balance is still in use") from exc

        return {"deleted": True, "item_id": item_id}

    @api.get("/advisor/payroll")
    def get_advisor_payroll() -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            with vault.read() as conn:
                profile = Repos(conn).get_payroll_profile()
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc

        return {"profile": dataclasses.asdict(profile) if profile is not None else None}

    @api.post("/advisor/payroll")
    def post_advisor_payroll(body: PayrollProfileBody) -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            with vault.write() as conn:
                saved = Repos(conn).upsert_payroll_profile(
                    UpsertPayrollProfile(
                        gross_pay_cents=body.gross_pay_cents,
                        pre_tax_401k_cents=body.pre_tax_401k_cents,
                        pre_tax_hsa_cents=body.pre_tax_hsa_cents,
                        pre_tax_other_cents=body.pre_tax_other_cents,
                        taxes_withheld_cents=body.taxes_withheld_cents,
                        cadence=body.cadence,
                    )
                )
                vault.append_audit(
                    conn,
                    "payroll_profile_saved",
                    payload={
                        "cadence": saved.cadence,
                        "gross_pay_cents": saved.gross_pay_cents,
                    },
                )
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc

        return dataclasses.asdict(saved)

    @api.get("/advisor/subscriptions")
    def get_advisor_subscriptions() -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            audit = compute_subscriptions_audit(vault)
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc

        return {
            "total_monthly_cents": audit.total_monthly_cents,
            "total_annual_cents": audit.total_annual_cents,
            "price_hike_count": audit.price_hike_count,
            "items": [dataclasses.asdict(item) for item in audit.items],
        }

    @api.get("/budgets")
    def get_budgets(period: str = "30d") -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            items = get_budgets_report(vault, period=period)
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc

        return {"period": period, "items": items}

    @api.post("/budgets")
    def post_budgets(body: BudgetUpsertBody) -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            upsert_budget(
                vault,
                body.category_id,
                body.limit_cents,
                period_kind=body.period_kind,
            )
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return {
            "ok": True,
            "category_id": body.category_id,
            "limit_cents": body.limit_cents,
        }

    @api.post("/advisor/debt-plan")
    def post_advisor_debt_plan(body: DebtPlanBody) -> dict[str, Any]:
        state.require_unlocked()
        debt_inputs = [
            DebtInput(
                name=d.name,
                balance_cents=d.balance_cents,
                apr_bps=d.apr_bps,
                min_payment_cents=d.min_payment_cents,
            )
            for d in body.debts
        ]
        comparison = compare_debt_strategies(
            debt_inputs,
            extra_monthly_cents=body.extra_monthly_cents,
        )
        return {
            "avalanche": dataclasses.asdict(comparison.avalanche),
            "snowball": dataclasses.asdict(comparison.snowball),
            "interest_saved_by_avalanche_cents": comparison.interest_saved_by_avalanche_cents,
            "months_saved_by_avalanche": comparison.months_saved_by_avalanche,
        }

    @api.get("/transactions")
    def get_transactions(  # noqa: PLR0913, PLR0917
        q: str = "",
        account_id: str | None = None,
        category_id: str | None = None,
        period: str | None = None,
        direction: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            page = query_transactions(
                vault,
                q=q,
                account_id=account_id,
                category_id=category_id,
                period=period,
                direction=direction,
                limit=limit,
                offset=offset,
            )
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc

        return {
            "items": [dataclasses.asdict(item) for item in page.items],
            "total_count": page.total_count,
            "filtered_net_cents": page.filtered_net_cents,
        }

    @api.patch("/transactions/{tx_id}")
    def patch_transaction(tx_id: str, body: UpdateTransactionBody) -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            tx_view, rule_id, retroactive_count = update_transaction(
                vault,
                tx_id,
                category_id=body.category_id,
                note=body.note,
                is_reimbursable=body.is_reimbursable,
                create_rule=body.create_rule,
            )
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return {
            "transaction": dataclasses.asdict(tx_view),
            "rule_id": rule_id,
            "retroactive_count": retroactive_count,
        }

    @api.post("/transactions/export")
    def post_transactions_export(body: ExportTransactionsBody) -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            export_path, count = export_transactions_csv(
                vault,
                paths,
                q=body.q,
                account_id=body.account_id,
                category_id=body.category_id,
                period=body.period,
                direction=body.direction,
            )
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return {
            "filename": export_path.name,
            "export_path": str(export_path),
            "row_count": count,
        }

    @api.get("/advisor/ollama-status")
    def get_advisor_ollama_status() -> dict[str, Any]:
        state.require_unlocked()
        status = OllamaClient().check_status()
        return {
            "available": status.available,
            "model": status.model,
            "installed_models": list(status.installed_models),
            "model_installed": status.model_installed,
            "error": status.error,
        }

    @api.post("/advisor/ask")
    def post_advisor_ask(body: AskBody) -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            result = ask_paydar(
                vault,
                body.question,
                use_ollama=body.use_ollama,
                model=body.model,
                history=[(turn.role, turn.content) for turn in body.history],
            )
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc

        return {
            "answer": result.answer,
            "facts_used": list(result.facts_used),
            "engine": result.engine,
            "model": result.model,
            "grounded": result.grounded,
            "ungrounded_numbers": list(result.ungrounded_numbers),
            "fallback_reason": result.fallback_reason,
            "offline": True,
        }

    @api.post("/ops/backup")
    def post_ops_backup() -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            backup_dir, manifest = create_backup(paths, vault)
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return {
            "backup_dir": str(backup_dir),
            "manifest": dataclasses.asdict(manifest),
        }

    @api.get("/ops/doctor")
    def get_ops_doctor() -> dict[str, Any]:
        report = run_doctor(paths)
        return {
            "ok": report.ok,
            "checks": [dataclasses.asdict(c) for c in report.checks],
        }

    api.include_router(build_money_router(state.require_unlocked))
    api.include_router(build_inbox_router(state.require_unlocked, paths, resolved_profiles_dir))
    api.include_router(build_people_router(state.require_unlocked, paths))
    api.include_router(build_planning_router(state.require_unlocked))
    # `/api/v1` is the stable contract; `/api/*` is a hidden alias kept for one release.
    app.include_router(api, prefix="/api/v1")
    app.include_router(api, prefix="/api", include_in_schema=False)
    return app


def export_openapi(paths: PaydarPaths) -> dict[str, Any]:
    """Return the `/api/v1` OpenAPI schema (never served over HTTP; exported as the mobile contract)."""
    return create_app(paths).openapi()
