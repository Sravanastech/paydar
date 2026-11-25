"""FastAPI local HTTP server for Paydar vault management, inbox ingestion, and dashboard."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from paydar_contracts.folder import PaydarPaths
from paydar_contracts.parse import AccountType, InboxMode
from pydantic import BaseModel, ConfigDict, Field

from paydar.categorize.rules import apply_correction_and_learn
from paydar.crypto.envelope import InvalidPassphrase, KdfParams
from paydar.crypto.lockstate import VaultLocked
from paydar.crypto.throttle import UnlockThrottled
from paydar.ingest.absorb import scan_and_import_inbox
from paydar.insights.safe_to_spend import compute_dashboard_insights
from paydar.store.repos import NewAccount, Repos
from paydar.store.vault import Vault

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_DEFAULT_PROFILES_DIR = Path(__file__).resolve().parents[4] / "parser" / "profiles"
_LIABILITY_TYPES = frozenset({"credit_card", "loan", "mortgage"})
_CSP_HEADER = "default-src 'self'; style-src 'self' 'unsafe-inline'"


class _StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PassphraseBody(_StrictBody):
    passphrase: str = Field(min_length=1)


class CategorizeBody(_StrictBody):
    category_id: str = Field(min_length=1)
    create_rule: bool = True


class CreateAccountBody(_StrictBody):
    display_label: str = Field(min_length=1, max_length=120)
    institution_key: str = Field(min_length=1, max_length=80)
    account_type: AccountType
    last4: str | None = Field(default=None, pattern=r"^\d{4}$")


class InboxScanBody(_StrictBody):
    mode: InboxMode = "retain"
    auto_create_accounts: bool = True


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


def _count_inbox_files(inbox: Path) -> int:
    if not inbox.exists():
        return 0
    return sum(
        1
        for p in inbox.rglob("*")
        if p.is_file() and not any(part.startswith(".") for part in p.relative_to(inbox).parts)
    )


def create_app(  # noqa: PLR0915
    paths: PaydarPaths,
    *,
    profiles_dir: Path | None = None,
    kdf: KdfParams | None = None,
) -> FastAPI:
    """Create the local-only FastAPI application bound to a PaydarPaths root."""
    app = FastAPI(title="Paydar Vault API", docs_url=None, redoc_url=None, openapi_url=None)
    state = _AppState(paths)
    resolved_profiles_dir = profiles_dir if profiles_dir is not None else _DEFAULT_PROFILES_DIR

    @app.middleware("http")
    async def _security_headers(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = _CSP_HEADER
        return response

    @app.get("/", response_model=None)
    def serve_index() -> Response:
        index_path = _STATIC_DIR / "index.html"
        if not index_path.is_file():
            raise HTTPException(status_code=404, detail="UI not installed")
        return FileResponse(index_path)

    @app.get("/static/{filename:path}", response_model=None)
    def serve_static(filename: str) -> Response:
        static_root = _STATIC_DIR.resolve()
        candidate = (static_root / filename).resolve()
        if static_root not in candidate.parents or not candidate.is_file():
            raise HTTPException(status_code=404, detail="Static asset not found")
        return FileResponse(candidate)

    @app.get("/api/status")
    def get_status() -> dict[str, Any]:
        initialized = state.is_initialized()
        unlocked = bool(state.vault is not None and state.vault.is_unlocked)
        return {
            "initialized": initialized,
            "unlocked": unlocked,
            "inbox_count": _count_inbox_files(paths.inbox),
        }

    @app.post("/api/init")
    def post_init(body: PassphraseBody) -> dict[str, Any]:
        if state.is_initialized():
            raise HTTPException(status_code=409, detail="Vault is already initialized")
        vault, recovery_key = Vault.init_new(paths, body.passphrase, kdf=kdf)
        state.vault = vault
        return {"initialized": True, "recovery_key": recovery_key}

    @app.post("/api/unlock")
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
        return {"unlocked": True, "report": report.model_dump()}

    @app.post("/api/lock")
    def post_lock() -> dict[str, Any]:
        if state.vault is not None:
            state.vault.lock()
        return {"unlocked": False}

    @app.get("/api/dashboard")
    def get_dashboard() -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            report = compute_dashboard_insights(vault)
            with vault.read() as conn:
                repos = Repos(conn)
                categories = repos.list_categories(active_only=True)
                accounts = repos.list_accounts(active_only=True)
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc

        cat_names = {c.category_id: c.name for c in categories}
        return {
            "safe_to_spend_cents": report.safe_to_spend_cents,
            "liquid_balance_cents": report.liquid_balance_cents,
            "upcoming_bills_cents": report.upcoming_bills_cents,
            "provisional": report.provisional,
            "as_of": report.as_of,
            "income_cents": report.income_cents,
            "net_spend_cents": report.net_spend_cents,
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
                }
                for a in accounts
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

    @app.get("/api/review")
    def get_review() -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            with vault.read() as conn:
                repos = Repos(conn)
                txs = repos.list_transactions(needs_review=True)
                categories = repos.list_categories(active_only=True)
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc

        return {
            "count": len(txs),
            "items": [
                {
                    "tx_id": t.tx_id,
                    "account_id": t.account_id,
                    "tx_date": t.tx_date,
                    "post_date": t.post_date,
                    "raw_description": t.raw_description,
                    "normalized_merchant": t.normalized_merchant,
                    "amount_cents": t.amount_cents,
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

    @app.post("/api/review/{tx_id}/categorize")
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

    @app.post("/api/accounts")
    def post_accounts(body: CreateAccountBody) -> dict[str, Any]:
        vault = state.require_unlocked()
        acct_class = "liability" if body.account_type in _LIABILITY_TYPES else "asset"
        try:
            with vault.write() as conn:
                repos = Repos(conn)
                acct = repos.create_account(
                    NewAccount(
                        display_label=body.display_label,
                        institution_key=body.institution_key,
                        account_class=acct_class,
                        account_type=body.account_type,
                        last4=body.last4,
                        include_in_sts=acct_class == "asset",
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

    @app.post("/api/inbox/scan")
    def post_inbox_scan(body: InboxScanBody) -> dict[str, Any]:
        vault = state.require_unlocked()
        try:
            outcomes = scan_and_import_inbox(
                vault,
                paths,
                profiles_dir=resolved_profiles_dir,
                mode=body.mode,
                auto_create_account=body.auto_create_accounts,
            )
        except VaultLocked as exc:
            raise HTTPException(status_code=423, detail="Vault is locked") from exc

        return {
            "files_processed": len(outcomes),
            "rows_inserted": sum(o.rows_inserted for o in outcomes),
            "outcomes": [o.model_dump() for o in outcomes],
        }

    return app
