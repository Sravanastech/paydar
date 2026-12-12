"""Statement-holder name normalisation and resolution against person aliases.

Holder names are PII: callers must never log them or put them in alerts or audit payloads.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from paydar.store.repos import Repos

_SUFFIXES = frozenset({"JR", "SR", "II", "III", "IV"})
_APOSTROPHE_RE = re.compile(r"['\u2019`]")
_PUNCT_RE = re.compile(r"[^\w\s]|_")


def normalize_holder_name(raw: str) -> str:
    """Upper-case, strip punctuation, drop middle initials and JR/SR/II/III/IV suffixes."""
    text = _APOSTROPHE_RE.sub("", raw.upper())
    tokens = _PUNCT_RE.sub(" ", text).split()
    while len(tokens) > 1 and tokens[-1] in _SUFFIXES:
        tokens.pop()
    if len(tokens) > 2:  # noqa: PLR2004 - first + last always survive
        middle = [t for t in tokens[1:-1] if len(t) > 1 and t not in _SUFFIXES]
        tokens = [tokens[0], *middle, tokens[-1]]
    return " ".join(tokens)


@dataclass(frozen=True, slots=True)
class HolderResolution:
    """Distinct person ids for the known names, plus the raw names that matched nobody."""

    person_ids: tuple[str, ...]
    unknown_names: tuple[str, ...]

    @property
    def role(self) -> str:
        return "joint" if len(self.person_ids) > 1 else "primary"


def resolve_holder_names(repos: Repos, names: Sequence[str]) -> HolderResolution:
    person_ids: list[str] = []
    unknown: list[str] = []
    for raw in names:
        norm = normalize_holder_name(raw)
        person = repos.find_person_by_alias(norm) if norm else None
        if person is None:
            unknown.append(raw)
        elif person.person_id not in person_ids:
            person_ids.append(person.person_id)
    return HolderResolution(person_ids=tuple(person_ids), unknown_names=tuple(unknown))


def link_holders(repos: Repos, account_id: str, resolution: HolderResolution) -> None:
    for person_id in resolution.person_ids:
        repos.link_account_holder(account_id, person_id, role=resolution.role)
