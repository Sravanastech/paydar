"""People-aware read helpers shared by insights and advisor (store layer, no ingest imports)."""

from __future__ import annotations

import json
from collections.abc import Collection

from paydar.store.repos import Repos

_MIN_SINGLE_NAME_LEN = 4


def excluded_account_ids(repos: Repos) -> frozenset[str]:
    """Accounts whose holders are all people with include_in_totals off.

    Accounts with no linked holder, or with at least one included holder, stay in totals.
    """
    included = {p.person_id: p.include_in_totals for p in repos.list_people()}
    holders_by_account: dict[str, list[bool]] = {}
    for holder in repos.list_account_holders():
        holders_by_account.setdefault(holder.account_id, []).append(
            included.get(holder.person_id, True)
        )
    return frozenset(
        account_id for account_id, flags in holders_by_account.items() if flags and not any(flags)
    )


def _json_names(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        decoded = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(decoded, list):
        return []
    return [str(n) for n in decoded if isinstance(n, str)]


def holder_name_terms(repos: Repos, *, reserved: Collection[str] = ()) -> tuple[str, ...]:
    """Known holder names (display names, aliases, printed names) for the outbound firewall.

    Multi-word names always count. A single-word person display name of 4+ characters counts
    too, unless it is part of a category id/name or a ``reserved`` word (payload keys and
    fixed values): those would match every payload and block every outbound request.
    """
    terms: set[str] = set()
    people = repos.list_people()
    terms.update(p.display_name for p in people)
    terms.update(repos.list_person_aliases())
    for stmt in repos.list_statements():
        terms.update(_json_names(stmt.holder_names_raw))
    for review in repos.list_holder_reviews():
        terms.update(_json_names(review.holder_names_raw))
    multi = {" ".join(t.split()) for t in terms if len(t.split()) > 1}

    safe = [w.casefold() for w in reserved]
    for category in repos.list_categories(active_only=False):
        safe.extend((category.category_id.casefold(), category.name.casefold()))
    single = {
        word
        for p in people
        if len(words := p.display_name.split()) == 1
        and len(word := words[0]) >= _MIN_SINGLE_NAME_LEN
        and not any(word.casefold() in token for token in safe)
    }
    return tuple(sorted(multi | single))
