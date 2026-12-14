"""Import audit: was every statement file read correctly and stored faithfully in the vault?

For each file in Inbox/ and Needs Attention/ the file is parsed again and compared with
what the vault holds for it (ingestion log, statements, transactions). Two outputs:

* ``summary_lines``: counts and statuses only, safe to print or share (no amounts,
  merchants, names, file names or account digits).
* ``render_report``: the full Markdown report with amounts, written only to Exports/.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from paydar_contracts.folder import PaydarPaths
from paydar_contracts.ids import new_job_id
from paydar_contracts.parse import ParsedStatement, ParseResult
from paydar_parser.worker import parse_file

from paydar.ingest.absorb import sha256_of, statement_files, top_folder
from paydar.ingest.accounts import account_class_for_type
from paydar.ledger.money import format_cents
from paydar.store.repos import Repos


@dataclass
class StatementAudit:
    institution: str
    account_type: str
    type_guessed: bool
    last4: str | None
    period_start: date
    period_end: date
    rows: int
    rows_sum_cents: int
    opening_cents: int | None
    closing_cents: int | None
    file_balance: str  # "balances_match" | "mismatch" | "no_balances"
    stored_account: str | None = None
    stored_account_type: str | None = None
    stored_rows: int | None = None
    stored_recon: str | None = None
    stored_delta_cents: int | None = None


@dataclass
class FileAudit:
    folder: str
    file_id: str
    location: str  # "Inbox" | "Needs Attention"
    parse_error: str | None = None
    log_status: str | None = None
    rows_parsed: int | None = None
    rows_inserted: int | None = None
    rows_duplicate: int | None = None
    statements: list[StatementAudit] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.issues


@dataclass
class AuditResult:
    files: list[FileAudit]
    vault_checked: bool
    coverage: dict[str, list[str]]  # folder -> months with a statement (YYYY-MM)
    gaps: dict[str, list[str]]  # folder -> months missing between first and last


def _file_balance(stmt: ParsedStatement) -> str:
    if stmt.opening_balance_cents is None or stmt.closing_balance_cents is None:
        return "no_balances"
    net = sum(r.amount_cents for r in stmt.rows)
    if stmt.opening_balance_cents + net == stmt.closing_balance_cents:
        return "balances_match"
    if (
        account_class_for_type(stmt.account_hint.account_type) == "liability"
        and stmt.opening_balance_cents - net == stmt.closing_balance_cents
    ):
        return "balances_match"
    return "mismatch"


def _statement_audit(stmt: ParsedStatement) -> StatementAudit:
    hint = stmt.account_hint
    return StatementAudit(
        institution=hint.institution_key,
        account_type=hint.account_type,
        type_guessed=hint.type_source == "default",
        last4=hint.last4,
        period_start=stmt.period_start,
        period_end=stmt.period_end,
        rows=len(stmt.rows),
        rows_sum_cents=sum(r.amount_cents for r in stmt.rows),
        opening_cents=stmt.opening_balance_cents,
        closing_cents=stmt.closing_balance_cents,
        file_balance=_file_balance(stmt),
    )


def _candidate_files(paths: PaydarPaths) -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    for location, root in (("Inbox", paths.inbox), ("Needs Attention", paths.needs_attention)):
        found.extend(
            (location, path)
            for path in statement_files(root)
            if not path.name.endswith(".README.txt")
        )
    return found


def _month_span(first: str, last: str) -> list[str]:
    y, m = int(first[:4]), int(first[5:7])
    out: list[str] = []
    while f"{y:04d}-{m:02d}" <= last:
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)  # noqa: PLR2004
    return out


def _check_vault(audit: FileAudit, repos: Repos, accounts: dict[str, tuple[str, str]]) -> None:
    log = repos.get_ingestion_log(audit.file_id)
    if log is None:
        audit.issues.append("never imported (scan Inbox)")
        return
    audit.log_status = log.status
    audit.rows_parsed, audit.rows_inserted = log.rows_parsed, log.rows_inserted
    audit.rows_duplicate = log.rows_duplicate
    if log.status == "awaiting_account":
        audit.issues.append("waiting for your account choice (Review Queue)")
        return
    if log.status == "holder_review":
        audit.issues.append("waiting for holder review (Review Queue)")
        return
    if log.status != "imported":
        audit.issues.append(f"not imported: {log.status}")
        return

    stored = [s for s in repos.list_statements() if s.file_sha256 == audit.file_id]
    for sa in audit.statements:
        match = next(
            (
                s
                for s in stored
                if s.period_start == sa.period_start.isoformat()
                and s.period_end == sa.period_end.isoformat()
                and (accounts.get(s.account_id, ("", ""))[1] == sa.account_type or len(stored) == 1)
            ),
            None,
        )
        if match is None:
            audit.issues.append(f"{sa.account_type} {sa.period_end:%Y-%m}: statement not in vault")
            continue
        label, acct_type = accounts.get(match.account_id, ("?", "?"))
        sa.stored_account, sa.stored_account_type = label, acct_type
        sa.stored_rows = len(repos.list_transactions(statement_id=match.statement_id))
        sa.stored_recon, sa.stored_delta_cents = match.recon_status, match.recon_delta_cents
        if acct_type != sa.account_type:
            audit.issues.append(
                f"{sa.period_end:%Y-%m}: read as {sa.account_type}, stored on a {acct_type} account"
            )
        if match.recon_status == "mismatch":
            audit.issues.append(f"{sa.period_end:%Y-%m}: vault reconciliation mismatch")

    if log.rows_inserted is not None and log.rows_duplicate is not None:
        parsed_rows = sum(sa.rows for sa in audit.statements)
        if log.rows_inserted + log.rows_duplicate != parsed_rows:
            audit.issues.append("row count differs between file and vault")
        stored_rows = sum(sa.stored_rows or 0 for sa in audit.statements)
        if stored_rows != log.rows_inserted:
            audit.issues.append("vault holds a different number of rows than were inserted")


def run_import_audit(
    paths: PaydarPaths,
    *,
    repos: Repos | None = None,
    profiles_dir: Path | None = None,
) -> AuditResult:
    """Audit every statement file; compare with the vault when ``repos`` is given."""
    accounts: dict[str, tuple[str, str]] = {}
    if repos is not None:
        accounts = {
            a.account_id: (a.display_label, a.account_type)
            for a in repos.list_accounts(active_only=False)
        }

    files: list[FileAudit] = []
    months: dict[str, set[str]] = defaultdict(set)
    for location, path in _candidate_files(paths):
        root = paths.inbox if location == "Inbox" else paths.needs_attention
        folder = top_folder(path, root) or f"({location}, loose)"
        sha = sha256_of(path)
        audit = FileAudit(folder=folder, file_id=sha, location=location)
        files.append(audit)

        parsed = parse_file(
            path, job_id=new_job_id(), expected_sha256=sha, profiles_dir=profiles_dir
        )
        if not isinstance(parsed, ParseResult):
            audit.parse_error = parsed.error_code
            audit.issues.append(f"not readable: {parsed.error_code}")
            continue
        audit.statements = [_statement_audit(s) for s in parsed.statements]
        for sa in audit.statements:
            months[folder].add(f"{sa.period_end:%Y-%m}")
            if sa.type_guessed:
                audit.issues.append(f"{sa.period_end:%Y-%m}: account type guessed")
            if sa.file_balance == "mismatch":
                audit.issues.append(
                    f"{sa.period_end:%Y-%m}: transactions don't add up to statement balances"
                )
        if location == "Needs Attention":
            audit.issues.append("parked in Needs Attention")
        if repos is not None:
            _check_vault(audit, repos, accounts)

    coverage = {f: sorted(m) for f, m in sorted(months.items())}
    gaps = {
        f: [m for m in _month_span(ms[0], ms[-1]) if m not in ms]
        for f, ms in coverage.items()
        if ms
    }
    return AuditResult(files=files, vault_checked=repos is not None, coverage=coverage, gaps=gaps)


def summary_lines(result: AuditResult) -> list[str]:
    """Counts and statuses only: no amounts, merchants, names, file names or digits."""
    total_stmts = sum(len(f.statements) for f in result.files)
    clean = sum(1 for f in result.files if f.ok)
    lines = [
        f"Files: {len(result.files)}  clean: {clean}  with issues: {len(result.files) - clean}"
        f"  statements read: {total_stmts}  vault compared: {'yes' if result.vault_checked else 'no'}",
    ]
    by_folder: dict[str, list[FileAudit]] = defaultdict(list)
    for f in result.files:
        by_folder[f.folder].append(f)
    for folder, items in sorted(by_folder.items()):
        stmts = [s for f in items for s in f.statements]
        bal = Counter(s.file_balance for s in stmts)
        recon = Counter(s.stored_recon for s in stmts if s.stored_recon)
        issues = Counter(i.split(": ", 1)[-1] for f in items for i in f.issues)
        lines.append(
            f"- {folder}: files {len(items)}, statements {len(stmts)}, "
            f"file balances {dict(bal)}"
            + (f", vault recon {dict(recon)}" if result.vault_checked else "")
            + (f", missing months {result.gaps.get(folder)}" if result.gaps.get(folder) else "")
            + (f"; issues {dict(issues)}" if issues else "")
        )
    return lines


def _money(cents: int | None) -> str:
    return "—" if cents is None else format_cents(cents)


def render_report(result: AuditResult, generated: str) -> str:
    """Full Markdown report with amounts. Keep it on this machine (Exports/)."""
    out = [
        "# Paydar import audit",
        "",
        f"Generated {generated}. Vault compared: {'yes' if result.vault_checked else 'no (files only)'}.",
        "",
        "## Summary",
        "",
        *summary_lines(result),
        "",
        "## Coverage by folder",
        "",
        "| Folder | Months with a statement | Missing months (may be no activity) |",
        "|---|---|---|",
    ]
    for folder, ms in result.coverage.items():
        out.append(
            f"| {folder} | {', '.join(ms)} | {', '.join(result.gaps.get(folder, [])) or '—'} |"
        )
    out += [
        "",
        "## Statements",
        "",
        "| Folder | Period | Type | Rows (file/vault) | Opening | Closing | Row total "
        "| File balance | Vault account | Vault recon | Vault delta |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for f in result.files:
        for s in f.statements:
            out.append(
                f"| {f.folder} | {s.period_start} → {s.period_end} | {s.account_type}"
                f"{' (guess)' if s.type_guessed else ''} | {s.rows}/"
                f"{'—' if s.stored_rows is None else s.stored_rows} | {_money(s.opening_cents)} "
                f"| {_money(s.closing_cents)} | {_money(s.rows_sum_cents)} | {s.file_balance} "
                f"| {s.stored_account or '—'} | {s.stored_recon or '—'} "
                f"| {_money(s.stored_delta_cents)} |"
            )
    out += ["", "## Issues", ""]
    any_issue = False
    for f in result.files:
        for issue in f.issues:
            any_issue = True
            out.append(f"- **{f.folder}** (file {f.file_id[:8]}, {f.location}): {issue}")
    if not any_issue:
        out.append("None.")
    out.append("")
    return "\n".join(out)
