"""People and statement-holder review routes ("Who is this?").

These responses are owner-facing and may contain holder names; never log them.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from typing import Any, Literal, Self

from fastapi import APIRouter, HTTPException
from paydar_contracts.folder import PaydarPaths
from paydar_contracts.parse import ParsedStatement
from pydantic import BaseModel, ConfigDict, Field, model_validator

from paydar.categorize.rules import reapply_categorization
from paydar.crypto.lockstate import VaultLocked
from paydar.ingest.absorb import finish_resolved_absorb_file
from paydar.ingest.holders import normalize_holder_name
from paydar.ingest.importer import resume_holder_review_in
from paydar.store.repos import NewPerson, PersonRow, Repos
from paydar.store.vault import Vault

Relationship = Literal[
    "self", "spouse", "partner", "child", "parent", "sibling", "dependent", "business", "other"
]
_MAX_MAPPINGS = 8


class _StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreatePersonBody(_StrictBody):
    display_name: str = Field(min_length=1, max_length=120)
    relationship: Relationship
    include_in_totals: bool = True


class UpdatePersonBody(_StrictBody):
    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    relationship: Relationship | None = None
    include_in_totals: bool | None = None


class HolderMapping(_StrictBody):
    name: str = Field(min_length=1, max_length=200)
    person_id: str | None = Field(default=None, min_length=1)
    new_person: CreatePersonBody | None = None

    @model_validator(mode="after")
    def _exactly_one_target(self) -> Self:
        if (self.person_id is None) == (self.new_person is None):
            msg = "map each name to exactly one of person_id or new_person"
            raise ValueError(msg)
        return self


class ResolveHolderBody(_StrictBody):
    mappings: list[HolderMapping] = Field(max_length=_MAX_MAPPINGS)


def _person_json(person: PersonRow) -> dict[str, Any]:
    return {
        "person_id": person.person_id,
        "display_name": person.display_name,
        "relationship": person.relationship,
        "include_in_totals": person.include_in_totals,
        "created_at": person.created_at,
    }


def _locked() -> HTTPException:
    return HTTPException(status_code=423, detail="Vault is locked")


def build_people_router(  # noqa: PLR0915
    require_unlocked: Callable[[], Vault], paths: PaydarPaths | None = None
) -> APIRouter:
    """Routes for people CRUD and resolving statements parked on an unknown holder."""
    router = APIRouter()

    @router.get("/people")
    def get_people() -> dict[str, Any]:
        vault = require_unlocked()
        try:
            with vault.read() as conn:
                people = Repos(conn).list_people()
        except VaultLocked as exc:
            raise _locked() from exc
        return {"people": [_person_json(p) for p in people]}

    @router.post("/people")
    def post_people(body: CreatePersonBody) -> dict[str, Any]:
        vault = require_unlocked()
        try:
            with vault.write() as conn:
                person = Repos(conn).create_person(
                    NewPerson(
                        display_name=body.display_name,
                        relationship=body.relationship,
                        include_in_totals=body.include_in_totals,
                    )
                )
        except VaultLocked as exc:
            raise _locked() from exc
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="A self person already exists") from exc
        return _person_json(person)

    @router.patch("/people/{person_id}")
    def patch_person(person_id: str, body: UpdatePersonBody) -> dict[str, Any]:
        vault = require_unlocked()
        try:
            with vault.write() as conn:
                person = Repos(conn).update_person(
                    person_id,
                    display_name=body.display_name,
                    relationship=body.relationship,
                    include_in_totals=body.include_in_totals,
                )
        except VaultLocked as exc:
            raise _locked() from exc
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="A self person already exists") from exc
        if person is None:
            raise HTTPException(status_code=404, detail="Person not found")
        return _person_json(person)

    @router.get("/holder-review")
    def get_holder_review() -> dict[str, Any]:
        vault = require_unlocked()
        items: list[dict[str, Any]] = []
        try:
            with vault.read() as conn:
                repos = Repos(conn)
                for review in repos.list_holder_reviews():
                    acct = repos.get_account(review.account_id)
                    stmt = ParsedStatement.model_validate_json(review.parsed_statement_json)
                    detected = []
                    for name in json.loads(review.holder_names_raw):
                        known = repos.find_person_by_alias(normalize_holder_name(name))
                        detected.append(
                            {"name": name, "person_id": known.person_id if known else None}
                        )
                    items.append(
                        {
                            "statement_id": review.statement_id,
                            "account_id": review.account_id,
                            "account_label": acct.display_label if acct else None,
                            "institution_key": acct.institution_key if acct else None,
                            "account_type": acct.account_type if acct else None,
                            "last4": acct.last4 if acct else None,
                            "period_start": stmt.period_start.isoformat(),
                            "period_end": stmt.period_end.isoformat(),
                            "detected_names": detected,
                        }
                    )
        except VaultLocked as exc:
            raise _locked() from exc
        return {"items": items}

    @router.post("/holder-review/{statement_id}/resolve")
    def post_resolve_holder(statement_id: str, body: ResolveHolderBody) -> dict[str, Any]:
        vault = require_unlocked()
        try:
            with vault.write() as conn:
                repos = Repos(conn)
                review = repos.get_holder_review(statement_id)
                if review is None:
                    raise HTTPException(status_code=404, detail="No statement awaiting review")
                detected = {normalize_holder_name(n) for n in json.loads(review.holder_names_raw)}
                unknown = {n for n in detected if repos.find_person_by_alias(n) is None}
                mapped = {normalize_holder_name(m.name): m for m in body.mappings}
                if not set(mapped) <= detected:
                    raise HTTPException(
                        status_code=400, detail="A mapped name was not detected on the statement"
                    )
                if not unknown <= set(mapped):
                    raise HTTPException(status_code=400, detail="Every unknown name must be mapped")

                for alias, mapping in mapped.items():
                    if mapping.person_id is not None:
                        person = repos.get_person(mapping.person_id)
                        if person is None:
                            raise HTTPException(status_code=404, detail="Person not found")
                    else:
                        assert mapping.new_person is not None  # noqa: S101 - validator guarantees
                        person = repos.create_person(
                            NewPerson(
                                display_name=mapping.new_person.display_name,
                                relationship=mapping.new_person.relationship,
                                include_in_totals=mapping.new_person.include_in_totals,
                            )
                        )
                    repos.add_person_alias(alias, person.person_id)

                inbox_mode = review.inbox_mode
                outcome = resume_holder_review_in(vault, conn, statement_id)
                person_ids = [
                    h.person_id for h in repos.list_account_holders(account_id=review.account_id)
                ]
        except VaultLocked as exc:
            raise _locked() from exc
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="A self person already exists") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Holder names still unresolved") from exc

        if paths is not None and inbox_mode == "absorb" and outcome.status == "imported":
            finish_resolved_absorb_file(vault, paths, outcome.file_sha256)
        # Resumed rows arrive uncategorized, like a fresh import: apply rules now.
        reapply_categorization(vault)
        return {
            "statement_id": statement_id,
            "status": outcome.status,
            "rows_inserted": outcome.rows_inserted,
            "rows_duplicate": outcome.rows_duplicate,
            "person_ids": person_ids,
        }

    return router
