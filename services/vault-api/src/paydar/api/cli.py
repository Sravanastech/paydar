"""Command-line interface for Paydar local encrypted personal finance vault."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import signal
import sys
import urllib.request
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import uvicorn
from paydar_contracts.folder import PaydarPaths
from paydar_parser.worker import ShapeError, shape_file

from paydar.api.http import create_app, export_openapi
from paydar.ingest.absorb import scan_and_import_inbox
from paydar.ingest.accounts import new_account_for
from paydar.insights.safe_to_spend import compute_dashboard_insights
from paydar.ledger.money import format_cents
from paydar.ops.backup import create_backup, restore_backup
from paydar.ops.data_check import render_report as render_data_check
from paydar.ops.data_check import run_data_check
from paydar.ops.data_check import summary_lines as data_check_lines
from paydar.ops.doctor import run_doctor
from paydar.ops.import_audit import render_report, run_import_audit, summary_lines
from paydar.ops.month_grid import GridError
from paydar.ops.reimport import ReimportBlocked, ReimportResult, plan_reimport, run_reimport
from paydar.ops.savetrack import build_savetrack, remember_template, remembered_template
from paydar.store.repos import Repos
from paydar.store.vault import Vault

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_DEFAULT_PROFILES_DIR = Path(__file__).resolve().parents[4] / "parser" / "profiles"
# Same default as scripts/paydar ("$PAYDAR_REPO/../../Paydar-Home"), so running the
# venv entry point directly opens the same vault as the wrapper.
_CLI_PARENTS = Path(__file__).resolve().parents
# Only from a source checkout (…/paydar/services/vault-api/src/paydar/api/cli.py): an
# installed copy lives in site-packages, where parents[7] means nothing.
_IN_CHECKOUT = len(_CLI_PARENTS) > 7 and _CLI_PARENTS[2].name == "src"  # noqa: PLR2004
_CHECKOUT_DEFAULT_HOME: Path | None = _CLI_PARENTS[7] / "Paydar-Home" if _IN_CHECKOUT else None


def _resolve_paths(home: str | None) -> PaydarPaths:
    if home:
        return PaydarPaths(Path(home).expanduser().resolve())
    env_home = os.environ.get("PAYDAR_HOME")
    if env_home:
        return PaydarPaths(Path(env_home).expanduser().resolve())
    if _CHECKOUT_DEFAULT_HOME is not None and _CHECKOUT_DEFAULT_HOME.is_dir():
        return PaydarPaths(_CHECKOUT_DEFAULT_HOME.resolve())
    return PaydarPaths((Path.home() / "Paydar").resolve())


def _get_passphrase(*, confirm: bool = False) -> str:
    env_pass = os.environ.get("PAYDAR_PASSPHRASE")
    if env_pass:
        return env_pass
    pw = getpass.getpass("Vault passphrase: ")
    if confirm:
        pw2 = getpass.getpass("Confirm passphrase: ")
        if pw != pw2:
            msg = "Passphrases do not match"
            raise ValueError(msg)
    return pw


def _open_and_unlock(paths: PaydarPaths) -> Vault:
    vault = Vault.open(paths)
    vault.unlock(_get_passphrase())
    return vault


_HOME_HELP = "Path to PAYDAR_HOME directory"


def _add_reimport_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_reimp = sub.add_parser(
        "reimport",
        help="Re-read already-imported statements with the current reader, keeping your reviews",
    )
    p_reimp.add_argument(
        "--folder",
        action="append",
        default=None,
        help="Only this Inbox folder (repeatable). Default: every imported file in Inbox",
    )
    p_reimp.add_argument("--yes", action="store_true", help="Skip the confirmation prompt")
    p_reimp.add_argument(
        "--port", type=int, default=3000, help="Port `paydar serve` uses (checked: must be closed)"
    )
    p_reimp.add_argument("--profiles-dir", default=None, help="Override CSV profiles directory")
    p_reimp.add_argument("--home", default=argparse.SUPPRESS, help=_HOME_HELP)


def _add_check_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_check = sub.add_parser(
        "data-check",
        help="Check that what Paydar shows is complete and right (read-only)",
    )
    p_check.add_argument("--home", default=argparse.SUPPRESS, help=_HOME_HELP)

    p_save = sub.add_parser(
        "savetrack",
        help="Fill a dated copy of the SaveTrack template with month-end balances",
    )
    p_save.add_argument(
        "--template", type=Path, default=None, help="savetrack-template.xlsx (remembered)"
    )
    p_save.add_argument("--out", type=Path, default=None, help="Folder (default: the template's)")
    p_save.add_argument("--home", default=argparse.SUPPRESS, help=_HOME_HELP)

    p_shape = sub.add_parser(
        "pdf-shape",
        help="Print a PDF's layout with names, numbers and holdings hidden (safe to share)",
    )
    p_shape.add_argument("file", type=Path, help="A PDF statement")
    p_shape.add_argument("--home", default=argparse.SUPPRESS, help=_HOME_HELP)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="paydar", description="Paydar local encrypted finance CLI"
    )
    parser.add_argument("--home", default=None, help=_HOME_HELP)
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize a new encrypted vault")
    p_init.add_argument("--home", default=argparse.SUPPRESS, help=_HOME_HELP)

    p_accounts = sub.add_parser("accounts", help="Manage financial accounts")
    acc_sub = p_accounts.add_subparsers(dest="accounts_cmd", required=True)

    p_acc_add = acc_sub.add_parser("add", help="Add an account")
    p_acc_add.add_argument("--institution", required=True, help="Institution key (e.g. synthbank)")
    p_acc_add.add_argument(
        "--type",
        dest="account_type",
        required=True,
        choices=[
            "checking",
            "savings",
            "cash",
            "brokerage_cash",
            "brokerage",
            "retirement",
            "credit_card",
            "loan",
            "mortgage",
        ],
        help="Account type",
    )
    p_acc_add.add_argument("--last4", default=None, help="Last 4 digits of account number")
    p_acc_add.add_argument("--label", required=True, help="Display label")
    p_acc_add.add_argument("--home", default=argparse.SUPPRESS, help=_HOME_HELP)

    p_acc_list = acc_sub.add_parser("list", help="List accounts")
    p_acc_list.add_argument("--home", default=argparse.SUPPRESS, help=_HOME_HELP)

    p_import = sub.add_parser("import", help="Scan and import statement files from Inbox")
    p_import.add_argument("--mode", choices=["retain", "absorb"], default="retain")
    p_import.add_argument("--auto-create-accounts", action="store_true")
    p_import.add_argument("--profiles-dir", default=None, help="Override CSV profiles directory")
    p_import.add_argument("--home", default=argparse.SUPPRESS, help=_HOME_HELP)

    p_report = sub.add_parser("report", help="Print Safe-to-Spend and cash-flow summary")
    p_report.add_argument(
        "--show-amounts",
        action="store_true",
        help="Show dollar amounts (redacted by default)",
    )
    p_report.add_argument("--home", default=argparse.SUPPRESS, help=_HOME_HELP)

    p_serve = sub.add_parser("serve", help="Run local FastAPI server (loopback only)")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=3000)
    p_serve.add_argument("--profiles-dir", default=None, help="Override CSV profiles directory")
    p_serve.add_argument(
        "--watch-seconds",
        type=float,
        default=30.0,
        help="Scan new Inbox files every N seconds while unlocked (0 turns it off)",
    )
    p_serve.add_argument("--home", default=argparse.SUPPRESS, help=_HOME_HELP)

    p_doctor = sub.add_parser("doctor", help="Run environment and vault safety diagnostics")
    p_doctor.add_argument("--home", default=argparse.SUPPRESS, help=_HOME_HELP)

    p_aimp = sub.add_parser(
        "audit-imports",
        help="Re-read every statement file and check it against the vault",
    )
    p_aimp.add_argument(
        "--files-only", action="store_true", help="Skip the vault comparison (no passphrase)"
    )
    p_aimp.add_argument("--profiles-dir", default=None, help="Override CSV profiles directory")
    p_aimp.add_argument("--home", default=argparse.SUPPRESS, help=_HOME_HELP)

    _add_reimport_parser(sub)

    _add_check_parsers(sub)

    p_openapi = sub.add_parser("openapi", help="Print the /api/v1 OpenAPI contract as JSON")
    p_openapi.add_argument("--home", default=argparse.SUPPRESS, help=_HOME_HELP)

    p_backup = sub.add_parser("backup", help="Create a verified encrypted vault backup")
    p_backup.add_argument("--dest", default=None, help="Destination directory for backup folder")
    p_backup.add_argument("--home", default=argparse.SUPPRESS, help=_HOME_HELP)

    p_restore = sub.add_parser("restore", help="Verify and restore an encrypted vault backup")
    p_restore.add_argument("backup_dir", help="Path to backup directory containing manifest.json")
    p_restore.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace an existing vault in the target home directory",
    )
    p_restore.add_argument("--home", default=argparse.SUPPRESS, help=_HOME_HELP)

    p_audit = sub.add_parser("audit-verify", help="Verify the SHA-256 hash-chained audit log")
    p_audit.add_argument("--home", default=argparse.SUPPRESS, help=_HOME_HELP)

    return parser


def _cmd_init(paths: PaydarPaths) -> int:
    passphrase = _get_passphrase(confirm=True)
    _, recovery_key = Vault.init_new(paths, passphrase)
    print(f"Initialized Paydar vault at {paths.root}")
    print(f"Recovery key (store offline): {recovery_key}")
    return 0


def _cmd_accounts_add(paths: PaydarPaths, args: argparse.Namespace) -> int:
    vault = _open_and_unlock(paths)
    try:
        with vault.write() as conn:
            acct = Repos(conn).create_account(
                new_account_for(args.label, args.institution, args.account_type, args.last4)
            )
        print(
            f"Added account {acct.account_id}: {acct.display_label} "
            f"[{acct.institution_key}/{acct.account_type}]"
        )
        return 0
    finally:
        vault.lock()


def _cmd_accounts_list(paths: PaydarPaths) -> int:
    vault = _open_and_unlock(paths)
    try:
        with vault.read() as conn:
            accounts = Repos(conn).list_accounts(active_only=True)
        for acct in accounts:
            suffix = f" ****{acct.last4}" if acct.last4 else ""
            print(
                f"{acct.account_id}  {acct.display_label}  ({acct.institution_key}/{acct.account_type}{suffix})"
            )
        return 0
    finally:
        vault.lock()


def _cmd_import(paths: PaydarPaths, args: argparse.Namespace) -> int:
    vault = _open_and_unlock(paths)
    profiles_dir = Path(args.profiles_dir).resolve() if args.profiles_dir else _DEFAULT_PROFILES_DIR
    try:
        outcomes = scan_and_import_inbox(
            vault,
            paths,
            profiles_dir=profiles_dir,
            mode=args.mode,
            auto_create_account=bool(args.auto_create_accounts),
        )
        inserted = sum(o.rows_inserted for o in outcomes)
        dups = sum(o.rows_duplicate for o in outcomes)
        print(f"Processed {len(outcomes)} file(s): {inserted} inserted, {dups} duplicates.")
        return 0
    finally:
        vault.lock()


def _cmd_report(paths: PaydarPaths, *, show_amounts: bool) -> int:
    vault = _open_and_unlock(paths)
    try:
        report = compute_dashboard_insights(vault)

        def _fmt(cents: int) -> str:
            return format_cents(cents) if show_amounts else "$***"

        print(f"As of:           {report.as_of}")
        print(f"Provisional:     {'yes' if report.provisional else 'no'}")
        print(f"Safe to spend:   {_fmt(report.safe_to_spend_cents)}")
        print(f"Liquid balance:  {_fmt(report.liquid_balance_cents)}")
        print(f"Upcoming bills:  {_fmt(report.upcoming_bills_cents)}")
        print(f"Monthly income:  {_fmt(report.income_cents)}")
        print(f"Monthly spend:   {_fmt(report.net_spend_cents)}")
        if report.by_category:
            print("Categories:")
            for cat in report.by_category:
                print(f"  - {cat.category_id}: {_fmt(cat.net_spend_cents)}")
        return 0
    finally:
        vault.lock()


def _cmd_serve(paths: PaydarPaths, args: argparse.Namespace) -> int:
    if args.host not in _LOOPBACK_HOSTS:
        print(
            f"Refusing to bind to non-loopback host '{args.host}'. Use 127.0.0.1 or localhost.",
            file=sys.stderr,
        )
        return 2
    profiles_dir = Path(args.profiles_dir).resolve() if args.profiles_dir else _DEFAULT_PROFILES_DIR
    app = create_app(paths, profiles_dir=profiles_dir, watch_seconds=max(0.0, args.watch_seconds))
    watcher = getattr(app.state, "inbox_watcher", None)
    # Two entry points (launcher vs venv) once pointed at different homes; always say which one.
    vault_state = "existing vault" if paths.enc_db_path.exists() else "no vault yet"
    print(f"Paydar home: {paths.root} ({vault_state})")
    print(f"Drop statements into: {paths.inbox}")
    print(f"Open: http://{args.host}:{args.port}")
    if watcher is not None:
        print(
            f"Inbox watch: new files import on their own while unlocked (every {args.watch_seconds:g}s)"
        )
        watcher.start()
    lock = _serve_lock_path(paths)
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(str(os.getpid()), encoding="utf-8")
    # uvicorn re-raises SIGTERM after a graceful shutdown; the default handler would kill the
    # process before `finally` runs and leave a stale lock. Exit through Python instead.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        # access_log off: request URLs carry search terms and ids that bypass the PII log
        # allowlist.
        uvicorn.run(app, host=args.host, port=args.port, access_log=False)
    finally:
        if watcher is not None:
            watcher.stop()
        lock.unlink(missing_ok=True)
    return 0


def _serve_lock_path(paths: PaydarPaths) -> Path:
    return paths.system / "serve.lock"


def _serve_lock_held(paths: PaydarPaths) -> bool:
    """Whether a live `paydar serve` holds this home (any host or port)."""
    try:
        pid = int(_serve_lock_path(paths).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False  # left behind by a crash
    except PermissionError:
        return True
    return True


def _cmd_doctor(paths: PaydarPaths) -> int:
    report = run_doctor(paths)
    for check in report.checks:
        tag = check.status.upper()
        print(f"[{tag}] {check.name}: {check.detail}")
    return 0 if report.ok else 1


def _cmd_openapi(paths: PaydarPaths) -> int:
    print(json.dumps(export_openapi(paths), indent=2, sort_keys=True))
    return 0


def _cmd_backup(paths: PaydarPaths, args: argparse.Namespace) -> int:
    vault = _open_and_unlock(paths)
    dest_dir = Path(args.dest).expanduser().resolve() if args.dest else None
    try:
        backup_dir, manifest = create_backup(paths, vault, dest_dir=dest_dir)
        print(f"Created backup at {backup_dir}")
        print(f"Vault ID:   {manifest.vault_id}")
        print(f"Audit head: seq={manifest.audit_seq} hash={manifest.audit_head_hash[:12]}...")
        return 0
    finally:
        vault.lock()


def _cmd_restore(paths: PaydarPaths, args: argparse.Namespace) -> int:
    backup_dir = Path(args.backup_dir).expanduser().resolve()
    passphrase = _get_passphrase()
    manifest = restore_backup(
        backup_dir,
        paths,
        passphrase=passphrase,
        overwrite=bool(args.overwrite),
    )
    print(f"Restored vault {manifest.vault_id} into {paths.root}")
    print(f"Verified audit head: seq={manifest.audit_seq} hash={manifest.audit_head_hash[:12]}...")
    return 0


def _cmd_audit_verify(paths: PaydarPaths) -> int:
    vault = _open_and_unlock(paths)
    try:
        ok, broken_seq = vault.verify_chain()
        if ok:
            print("Audit chain OK")
            return 0
        print(f"Audit chain BROKEN at seq {broken_seq}", file=sys.stderr)
        return 1
    finally:
        vault.lock()


def _export_stamp() -> str:
    return datetime.now(tz=UTC).strftime("%Y%m%d-%H%M%S")


def _write_private_export(
    paths: PaydarPaths, prefix: str, text: str, *, stamp: str | None = None
) -> Path:
    """Write a report only the owner can read (never world-readable, not even briefly).

    Never overwrites: a second report in the same second gets a ``-2``, ``-3`` ... suffix.
    """
    paths.exports.mkdir(mode=0o700, parents=True, exist_ok=True)
    base = f"{prefix}-{stamp or _export_stamp()}"
    for n in range(1, 1000):
        path = paths.exports / (f"{base}.md" if n == 1 else f"{base}-{n}.md")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        return path
    msg = f"too many {prefix} reports this second"
    raise FileExistsError(msg)


def _cmd_audit_imports(paths: PaydarPaths, args: argparse.Namespace) -> int:
    profiles = Path(args.profiles_dir) if args.profiles_dir else _DEFAULT_PROFILES_DIR
    if args.files_only:
        result = run_import_audit(paths, profiles_dir=profiles)
    else:
        vault = _open_and_unlock(paths)
        try:
            with vault.read() as conn:
                result = run_import_audit(paths, repos=Repos(conn), profiles_dir=profiles)
        finally:
            vault.lock()
    stamp = _export_stamp()
    report_path = _write_private_export(
        paths, "import-audit", render_report(result, stamp), stamp=stamp
    )
    for line in summary_lines(result):
        print(line)
    print(f"Full report (with amounts, keep private): {report_path}")
    return 0 if all(f.ok for f in result.files) else 2


def _cmd_data_check(paths: PaydarPaths) -> int:
    vault = _open_and_unlock(paths)
    try:
        report = run_data_check(vault)
    finally:
        vault.lock()
    stamp = _export_stamp()
    report_path = _write_private_export(
        paths, "data-check", render_data_check(report, stamp), stamp=stamp
    )
    for line in data_check_lines(report):
        print(line)
    print(f"Full report (names and amounts, keep private): {report_path}")
    return 0 if report.status == "green" else 1


def _cmd_savetrack(paths: PaydarPaths, args: argparse.Namespace) -> int:
    vault = _open_and_unlock(paths)
    try:
        template = (
            remember_template(vault, Path(args.template))
            if args.template is not None
            else remembered_template(vault)
        )
        if template is None or not template.is_file():
            print("Template not found. Pass --template once; Paydar remembers it.", file=sys.stderr)
            return 1
        result = build_savetrack(vault, template, out_dir=args.out)
    except GridError as exc:
        print(f"Template not usable: {exc}", file=sys.stderr)
        return 1
    finally:
        vault.lock()
    for row, count in result.accounts_by_row.items():
        print(f"{row}: {count} account(s)")
    print(f"Months filled: {result.months_filled}")
    if result.accounts_not_placed:
        print(f"Accounts with no row in the template: {result.accounts_not_placed}")
    if result.rows_missing_in_template:
        print(f"Rows not in the template, left out: {', '.join(result.rows_missing_in_template)}")
    if result.values_from_failed_math:
        print(
            f"Values from statements whose math failed: {result.values_from_failed_math}"
            " (run paydar data-check)"
        )
    print(f"Saved (keep private): {result.path}")
    return 0


def _cmd_pdf_shape(args: argparse.Namespace) -> int:
    try:
        lines = shape_file(Path(args.file))
    except ShapeError as exc:
        print(f"Could not read the layout: {exc}", file=sys.stderr)
        return 1
    print("# Paydar PDF shape: listed words kept, digits shown as 9, other words as x / X.")
    print("# Read it before sharing. Nothing else from the file is printed.")
    for line in lines:
        print(line)
    return 0


def _write_unmatched_report(paths: PaydarPaths, result: ReimportResult) -> Path | None:
    if not result.annotations_unmatched:
        return None
    lines = [
        "# Reviews that could not be carried over",
        "",
        "These transactions changed on re-read (date or amount), so set them again in Review.",
        "",
        "| Date | Amount | Merchant | Category | Note | Reimbursable | Tags | Splits |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for ann in result.annotations_unmatched:
        splits = "; ".join(
            f"{cat} {format_cents(cents)}{f' ({note})' if note else ''}"
            for cat, cents, note in ann.splits
        )
        lines.append(
            f"| {ann.post_date} | {format_cents(ann.amount_cents)} | {ann.merchant} "
            f"| {ann.category_id or ''} | {ann.note or ''} "
            f"| {'yes' if ann.is_reimbursable else ''} | {len(ann.tag_ids) or ''} | {splits} |"
        )
    return _write_private_export(paths, "reimport-unmatched", "\n".join(lines) + "\n")


def _confirm(prompt: str) -> bool:
    try:
        return input(prompt).strip().lower() == "y"
    except EOFError:  # no terminal to answer: never assume yes
        return False


def _server_running(port: int) -> bool:
    """Whether `paydar serve` answers on this port (it holds its own copy of the vault)."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/status", timeout=1) as resp:
            body = json.loads(resp.read())
    except (OSError, ValueError):
        return False
    return isinstance(body, dict) and "unlocked" in body


def _cmd_reimport(paths: PaydarPaths, args: argparse.Namespace) -> int:
    profiles = Path(args.profiles_dir) if args.profiles_dir else _DEFAULT_PROFILES_DIR
    folders = set(args.folder) if args.folder else None
    if _serve_lock_held(paths) or _server_running(args.port):
        print(
            "Paydar is open (paydar serve is running). Close it first: it keeps its own copy "
            "of the vault and would overwrite the re-import when it next saves.",
            file=sys.stderr,
        )
        return 2
    print(f"Paydar home: {paths.root}")
    vault = _open_and_unlock(paths)
    try:
        plan = plan_reimport(paths, vault, folders)
        if not plan.file_ids:
            print("Nothing to re-import: no imported statement files found in Inbox.")
            return 0
        print(f"Files to re-read:      {len(plan.file_ids)} in {len(plan.folders)} folder(s)")
        print(f"Statements replaced:   {plan.statements}")
        print(f"Transactions replaced: {plan.transactions}")
        print(f"Your reviews to keep:  {plan.owner_annotations}")
        if not args.yes and not _confirm("Back up the vault and re-import? [y/N] "):
            print("Cancelled. Nothing changed.")
            return 1
        backup_dir, _ = create_backup(paths, vault)
        print(f"Backup created: {backup_dir}")
        try:
            result = run_reimport(paths, vault, folders, profiles_dir=profiles)
        except ReimportBlocked as blocked:
            print("Nothing changed. These files would not import cleanly:", file=sys.stderr)
            for folder, status in blocked.problems:
                print(f"  - {folder}: {status}", file=sys.stderr)
            print("Fix them in the app, or re-import other folders with --folder.", file=sys.stderr)
            return 2
        ok, broken_seq = vault.verify_chain()
    finally:
        vault.lock()
    print(
        f"Files re-imported:     {result.files} (unreadable, left as they were: {result.files_failed})"
    )
    print(
        f"Transactions: removed {result.transactions_removed}, imported {result.transactions_imported}"
    )
    print(f"Reviews kept:          {result.annotations_restored}")
    print(f"Reviews to redo:       {len(result.annotations_unmatched)}")
    print(f"Empty accounts closed: {result.accounts_deactivated}")
    if result.goals_on_closed_accounts:
        print(
            f"Goals linked to a closed account: {result.goals_on_closed_accounts} "
            "(re-link them in Goals)"
        )
    if result.transfers_unpaired:
        print(f"Transfers left without their other side: {result.transfers_unpaired}")
    report = _write_unmatched_report(paths, result)
    if report is not None:
        print(f"List of reviews to redo (keep private): {report}")
    print("Audit chain OK" if ok else f"Audit chain BROKEN at seq {broken_seq}")
    print("Start the app again with: paydar serve")
    return 0 if ok and result.files_failed == 0 else 2


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for `paydar`."""
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    paths = _resolve_paths(args.home)

    handlers = {
        "init": lambda: _cmd_init(paths),
        "accounts": lambda: (
            _cmd_accounts_add(paths, args)
            if args.accounts_cmd == "add"
            else _cmd_accounts_list(paths)
        ),
        "import": lambda: _cmd_import(paths, args),
        "report": lambda: _cmd_report(paths, show_amounts=bool(args.show_amounts)),
        "serve": lambda: _cmd_serve(paths, args),
        "doctor": lambda: _cmd_doctor(paths),
        "openapi": lambda: _cmd_openapi(paths),
        "backup": lambda: _cmd_backup(paths, args),
        "restore": lambda: _cmd_restore(paths, args),
        "audit-verify": lambda: _cmd_audit_verify(paths),
        "audit-imports": lambda: _cmd_audit_imports(paths, args),
        "reimport": lambda: _cmd_reimport(paths, args),
        "data-check": lambda: _cmd_data_check(paths),
        "pdf-shape": lambda: _cmd_pdf_shape(args),
        "savetrack": lambda: _cmd_savetrack(paths, args),
    }
    handler = handlers.get(str(args.command))
    return handler() if handler is not None else 1


if __name__ == "__main__":
    raise SystemExit(main())
