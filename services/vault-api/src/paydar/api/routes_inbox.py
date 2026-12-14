"""'Which account is this?' routes: statements Paydar could read but not place.

A file lands here (ingestion status ``awaiting_account``) when the statement never said
what kind of account it is, or a card number is missing while that bank has several
cards. The owner picks an existing account or creates one; the file is then imported.
Later statements of a known bank with a guessed type reuse that choice automatically
(see ``resolve_account``). File names are never returned.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Self

from fastapi import APIRouter, HTTPException
from paydar_contracts.folder import PaydarPaths
from paydar_contracts.ids import new_job_id
from paydar_contracts.parse import AccountType, InboxMode, ParseResult
from paydar_parser.worker import parse_file
from pydantic import BaseModel, ConfigDict, Field, model_validator

from paydar.crypto.lockstate import VaultLocked
from paydar.ingest.absorb import file_meta, files_by_sha, finish_resolved_absorb_file
from paydar.ingest.accounts import new_account_for
from paydar.ingest.importer import import_parsed_in
from paydar.store.repos import IngestionLogRow, Repos
from paydar.store.vault import Vault


class _StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewAccountChoice(_StrictBody):
    display_label: str = Field(min_length=1, max_length=120)
    account_type: AccountType


class AssignBody(_StrictBody):
    account_id: str | None = Field(default=None, min_length=1, max_length=64)
    new_account: NewAccountChoice | None = None
    # The mode of the scan that parked the file: absorb archives it once imported.
    inbox_mode: InboxMode = "retain"

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        if (self.account_id is None) == (self.new_account is None):
            msg = "Give exactly one of account_id or new_account"
            raise ValueError(msg)
        return self


def _locked() -> HTTPException:
    return HTTPException(status_code=423, detail="Vault is locked")


def _create_account(repos: Repos, choice: NewAccountChoice, parsed: ParseResult) -> str:
    hint = parsed.statements[0].account_hint
    acct = repos.create_account(
        new_account_for(choice.display_label, hint.institution_key, choice.account_type, hint.last4)
    )
    return acct.account_id


def _check_assignable(repos: Repos, file_id: str, body: AssignBody) -> IngestionLogRow:
    log = repos.get_ingestion_log(file_id)
    if log is None or log.status != "awaiting_account":
        raise HTTPException(status_code=404, detail="No file awaiting an account")
    if body.account_id is not None:
        acct = repos.get_account(body.account_id)
        if acct is None:
            raise HTTPException(status_code=404, detail="Account not found")
        if not acct.is_active:
            raise HTTPException(status_code=409, detail="That account is closed")
    return log


def build_inbox_router(
    require_unlocked: Callable[[], Vault],
    paths: PaydarPaths,
    profiles_dir: Path | None,
) -> APIRouter:
    router = APIRouter()

    def _parse(path: Path, sha: str) -> ParseResult | None:
        parsed = parse_file(
            path, job_id=new_job_id(), expected_sha256=sha, profiles_dir=profiles_dir
        )
        return parsed if isinstance(parsed, ParseResult) else None

    @router.get("/inbox/awaiting", responses={423: {"description": "Vault is locked"}})
    def get_awaiting() -> dict[str, Any]:
        vault = require_unlocked()
        try:
            with vault.read() as conn:
                repos = Repos(conn)
                logs = repos.list_ingestion_logs(status="awaiting_account")
                accounts = repos.list_accounts(active_only=True)
        except VaultLocked as exc:
            raise _locked() from exc

        files = files_by_sha(paths.inbox, {log.file_sha256 for log in logs})
        items: list[dict[str, Any]] = []
        for sha, path in files.items():
            parsed = _parse(path, sha)
            if parsed is None or not parsed.statements:
                continue
            stmt = parsed.statements[0]
            hint = stmt.account_hint
            items.append(
                {
                    "file_id": sha,
                    "institution_key": hint.institution_key,
                    "guessed_type": hint.account_type,
                    "type_is_guess": hint.type_source == "default",
                    "last4": hint.last4,
                    "period_start": stmt.period_start.isoformat(),
                    "period_end": stmt.period_end.isoformat(),
                    "statements": len(parsed.statements),
                    "rows": sum(len(s.rows) for s in parsed.statements),
                }
            )
        items.sort(key=lambda i: (i["institution_key"], i["period_end"]))
        return {
            "items": items,
            "accounts": [
                {
                    "account_id": a.account_id,
                    "display_label": a.display_label,
                    "institution_key": a.institution_key,
                    "account_type": a.account_type,
                    "last4": a.last4,
                }
                for a in accounts
            ],
        }

    @router.post(
        "/inbox/awaiting/{file_id}/assign",
        responses={
            404: {"description": "No such file awaiting an account, or account not found"},
            409: {"description": "Account closed, or the file could not be placed in it"},
            422: {"description": "Give exactly one of account_id or new_account"},
            423: {"description": "Vault is locked"},
        },
    )
    def post_assign(file_id: str, body: AssignBody) -> dict[str, Any]:
        vault = require_unlocked()
        try:
            with vault.read() as conn:
                log = _check_assignable(Repos(conn), file_id, body)
        except VaultLocked as exc:
            raise _locked() from exc

        path = files_by_sha(paths.inbox, {file_id}).get(file_id)
        if path is None:
            raise HTTPException(status_code=404, detail="File is no longer in Inbox")
        parsed = _parse(path, file_id)
        if parsed is None or not parsed.statements:
            raise HTTPException(status_code=422, detail="File could not be read")

        meta = file_meta(path, file_id, name_hint=log.source_name_hint)
        try:
            # One transaction: a new account never outlives an import that did not happen.
            with vault.write() as conn:
                repos = Repos(conn)
                # Again under the write lock: a double click or a scan may have taken it.
                _check_assignable(repos, file_id, body)
                account_id = body.account_id
                if body.new_account is not None:
                    account_id = _create_account(repos, body.new_account, parsed)
                outcome = import_parsed_in(
                    vault, conn, parsed, meta, inbox_mode="retain", force_account_id=account_id
                )
                if outcome.status == "awaiting_account":
                    raise HTTPException(
                        status_code=409, detail="The file could not be placed in that account"
                    )
                # Re-import reads this to keep the owner's placement.
                vault.append_audit(
                    conn,
                    "file_account_assigned",
                    subject_id=file_id,
                    payload={"account_id": account_id},
                )
            if body.inbox_mode == "absorb" and outcome.status == "imported":
                finish_resolved_absorb_file(vault, paths, file_id)
        except VaultLocked as exc:
            raise _locked() from exc

        return {
            "status": outcome.status,
            "account_id": account_id,
            "rows_inserted": outcome.rows_inserted,
            "recon_statuses": list(outcome.recon_statuses),
        }

    return router
