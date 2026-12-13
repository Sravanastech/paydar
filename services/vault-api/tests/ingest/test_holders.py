"""Statement-holder resolution at ingest (Wave 1.2): link known holders, park unknown ones."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from paydar.crypto.envelope import KdfParams
from paydar.ingest.holders import normalize_holder_name
from paydar.ingest.importer import import_parsed, resume_holder_review
from paydar.store.repos import NewPerson, Repos
from paydar.store.vault import Vault
from paydar_contracts.folder import PaydarPaths
from paydar_contracts.parse import AccountHint, FileMeta, ParsedRow, ParsedStatement, ParseResult

_PASS = "holder-test-passphrase"  # noqa: S105 - test fixture


@pytest.fixture
def vault(tmp_path: Path) -> Iterator[Vault]:
    v, _ = Vault.init_new(PaydarPaths(tmp_path / "home"), _PASS, kdf=KdfParams.TEST)
    v.unlock(_PASS)
    yield v
    v.lock()


def _statement(last4: str, names: tuple[str, ...]) -> ParsedStatement:
    return ParsedStatement(
        account_hint=AccountHint(institution_key="chase", account_type="checking", last4=last4),
        period_start=date(2026, 7, 1),
        period_end=date(2026, 7, 31),
        opening_balance_cents=100_000,
        closing_balance_cents=150_000,
        balance_source="statement",
        rows=[
            ParsedRow(
                post_date=date(2026, 7, 5),
                amount_cents=50_000,
                raw_description="ACME CORP PAYROLL",
            )
        ],
        holder_names_hint=names,
    )


def _parsed(*stmts: ParsedStatement, tag: str = "a") -> tuple[ParseResult, FileMeta]:
    sha = hashlib.sha256(f"holder-{tag}".encode()).hexdigest()
    now = datetime.now(tz=UTC)
    meta = FileMeta(
        file_sha256=sha,
        source_name_hint=f"stmt-{tag}.pdf",
        size_bytes=1,
        file_mtime=now,
        detected_at=now,
    )
    result = ParseResult(
        job_id=f"job-{tag}",
        file_sha256=sha,
        parser_id="pdf_v1",
        file_format="pdf",
        statements=list(stmts),
    )
    return result, meta


def _person(vault: Vault, name: str, alias: str, relationship: str = "self") -> str:
    with vault.write() as conn:
        repos = Repos(conn)
        seeded_self = repos.get_self_person() if relationship == "self" else None
        person = seeded_self or repos.create_person(
            NewPerson(display_name=name, relationship=relationship)
        )
        repos.add_person_alias(normalize_holder_name(alias), person.person_id)
        return person.person_id


def test_known_alias_links_account_holder(vault: Vault) -> None:
    jane = _person(vault, "Jane", "JANE SAMPLE")
    parsed, meta = _parsed(_statement("1111", ("JANE Q SAMPLE",)))

    outcome = import_parsed(vault, parsed, meta, auto_create_account=True)

    assert outcome.status == "imported"
    assert outcome.rows_inserted == 1
    with vault.read() as conn:
        repos = Repos(conn)
        holders = repos.list_account_holders()
        assert [(h.person_id, h.role) for h in holders] == [(jane, "primary")]
        stmt = repos.get_statement(outcome.statement_ids[0])
        assert stmt is not None
        assert stmt.holder_names_raw is not None
        assert repos.list_holder_reviews() == []


def test_unknown_holder_parks_statement_and_raises_alert(vault: Vault) -> None:
    parsed, meta = _parsed(_statement("2222", ("JANE Q SAMPLE",)))

    outcome = import_parsed(vault, parsed, meta, auto_create_account=True)

    assert outcome.status == "holder_review"
    assert outcome.rows_inserted == 0
    with vault.read() as conn:
        repos = Repos(conn)
        assert repos.list_transactions() == []
        assert repos.list_statements() == []
        reviews = repos.list_holder_reviews()
        assert len(reviews) == 1
        parked_id = reviews[0].statement_id
        alerts = repos.list_unread_alerts()
        assert [(a.kind, a.ref_id) for a in alerts] == [("holder_unknown", parked_id)]
        assert "SAMPLE" not in repr(alerts[0]).upper()
        log = repos.get_ingestion_log(meta.file_sha256)
        assert log is not None
        assert log.status == "holder_review"

    # Re-importing the same file must neither duplicate the parked statement nor the alert.
    again = import_parsed(vault, parsed, meta, auto_create_account=True)
    assert again.status == "holder_review"
    with vault.read() as conn:
        repos = Repos(conn)
        assert len(repos.list_holder_reviews()) == 1
        assert len(repos.list_unread_alerts()) == 1

    # Owner maps the name; the statement resumes and its transactions now count.
    jane = _person(vault, "Jane", "JANE Q SAMPLE")
    resumed = resume_holder_review(vault, parked_id)
    assert resumed.status == "imported"
    assert resumed.rows_inserted == 1
    assert resumed.statement_ids == [parked_id]
    with vault.read() as conn:
        repos = Repos(conn)
        assert len(repos.list_transactions()) == 1
        assert [s.statement_id for s in repos.list_statements()] == [parked_id]
        assert repos.list_holder_reviews() == []
        assert [h.person_id for h in repos.list_account_holders()] == [jane]
        assert repos.list_unread_alerts() == []
        log = repos.get_ingestion_log(meta.file_sha256)
        assert log is not None
        assert log.status == "imported"
        assert log.rows_inserted == 1


def test_resume_refuses_while_names_unknown(vault: Vault) -> None:
    parsed, meta = _parsed(_statement("3333", ("JANE Q SAMPLE",)))
    import_parsed(vault, parsed, meta, auto_create_account=True)
    with vault.read() as conn:
        parked_id = Repos(conn).list_holder_reviews()[0].statement_id
    with pytest.raises(ValueError, match="unresolved") as exc_info:
        resume_holder_review(vault, parked_id)
    assert "SAMPLE" not in str(exc_info.value)
    with pytest.raises(LookupError):
        resume_holder_review(vault, "no-such-statement")


def test_two_holders_marks_joint(vault: Vault) -> None:
    jane = _person(vault, "Jane", "JANE SAMPLE")
    john = _person(vault, "John", "JOHN SAMPLE", relationship="spouse")
    parsed, meta = _parsed(_statement("4444", ("JANE Q SAMPLE", "JOHN R SAMPLE JR")))

    outcome = import_parsed(vault, parsed, meta, auto_create_account=True)

    assert outcome.status == "imported"
    with vault.read() as conn:
        holders = Repos(conn).list_account_holders()
    assert {(h.person_id, h.role) for h in holders} == {(jane, "joint"), (john, "joint")}


def test_mixed_file_imports_known_and_parks_unknown(vault: Vault) -> None:
    _person(vault, "Jane", "JANE SAMPLE")
    parsed, meta = _parsed(
        _statement("5555", ("JANE SAMPLE",)),
        _statement("6666", ("MARY SAMPLE",)),
        tag="mixed",
    )
    outcome = import_parsed(vault, parsed, meta, auto_create_account=True)
    assert outcome.status == "holder_review"
    assert outcome.rows_inserted == 1
    with vault.read() as conn:
        repos = Repos(conn)
        assert len(repos.list_transactions()) == 1
        assert len(repos.list_holder_reviews()) == 1


def test_statement_without_hint_imports_unchanged(vault: Vault) -> None:
    parsed, meta = _parsed(_statement("7777", ()), tag="nohint")
    outcome = import_parsed(vault, parsed, meta, auto_create_account=True)
    assert outcome.status == "imported"
    with vault.read() as conn:
        assert Repos(conn).list_account_holders() == []


_SUFFIXES = ("JR", "SR", "II", "III", "IV")
_name_part = st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=2, max_size=12).filter(
    lambda s: s.upper() not in _SUFFIXES
)


def _recase(text: str, mode: int) -> str:
    if mode == 0:
        return text.upper()
    if mode == 1:
        return text.lower()
    return text.title()


@given(
    first=_name_part,
    last=_name_part,
    initial=st.one_of(st.none(), st.sampled_from("abcdefghijklmnopqrstuvwxyz")),
    dot=st.booleans(),
    suffix=st.one_of(st.none(), st.sampled_from(_SUFFIXES)),
    comma=st.booleans(),
    case_mode=st.integers(min_value=0, max_value=2),
)
def test_name_variants_normalize_equal(  # noqa: PLR0913, PLR0917
    first: str,
    last: str,
    initial: str | None,
    dot: bool,
    suffix: str | None,
    comma: bool,
    case_mode: int,
) -> None:
    parts = [first]
    if initial is not None:
        parts.append(initial + ("." if dot else ""))
    parts.append(last)
    variant = " ".join(parts)
    if suffix is not None:
        variant += ("," if comma else "") + " " + suffix
    variant = _recase(variant, case_mode)

    canonical = normalize_holder_name(f"{first} {last}")
    assert normalize_holder_name(variant) == canonical
    assert canonical == f"{first} {last}".upper()


def test_concurrent_scans_park_a_statement_once(
    vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    parsed, meta = _parsed(_statement("3333", ("JANE Q SAMPLE",)), tag="race")
    assert import_parsed(vault, parsed, meta, auto_create_account=True).status == "holder_review"

    # A second scan read the log before the first scan committed: its pre-check saw nothing.
    real_get = Repos.get_ingestion_log
    calls = {"n": 0}

    def _stale_once(self: Repos, file_sha256: str) -> object:
        calls["n"] += 1
        return None if calls["n"] == 1 else real_get(self, file_sha256)

    monkeypatch.setattr(Repos, "get_ingestion_log", _stale_once)
    again = import_parsed(vault, parsed, meta, auto_create_account=True)
    monkeypatch.undo()

    assert again.status == "holder_review"
    with vault.read() as conn:
        repos = Repos(conn)
        assert len(repos.list_holder_reviews()) == 1
        assert len(repos.list_unread_alerts()) == 1
