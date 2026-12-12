"""People-aware read helpers shared by insights and advisor (store layer, no ingest imports)."""

from __future__ import annotations

import json

from paydar.store.repos import Repos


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


def holder_name_terms(repos: Repos) -> tuple[str, ...]:
    """Known multi-word holder names (display names, aliases, printed names) for the firewall.

    Single words are skipped: a one-word nickname would match ordinary payload keys and
    category ids and block every outbound request.
    """
    terms: set[str] = set()
    terms.update(p.display_name for p in repos.list_people())
    terms.update(repos.list_person_aliases())
    for stmt in repos.list_statements():
        terms.update(_json_names(stmt.holder_names_raw))
    for review in repos.list_holder_reviews():
        terms.update(_json_names(review.holder_names_raw))
    return tuple(sorted({" ".join(t.split()) for t in terms if len(t.split()) > 1}))
