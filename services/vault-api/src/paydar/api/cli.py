"""Command-line interface for Paydar local encrypted personal finance vault."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

import uvicorn
from paydar_contracts.folder import PaydarPaths

from paydar.api.http import create_app, export_openapi
from paydar.ingest.absorb import scan_and_import_inbox
from paydar.insights.safe_to_spend import compute_dashboard_insights
from paydar.ledger.money import format_cents
from paydar.ops.backup import create_backup, restore_backup
from paydar.ops.doctor import run_doctor
from paydar.store.repos import NewAccount, Repos
from paydar.store.vault import Vault

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_LIABILITY_TYPES = frozenset({"credit_card", "loan", "mortgage"})
_DEFAULT_PROFILES_DIR = Path(__file__).resolve().parents[4] / "parser" / "profiles"


def _resolve_paths(home: str | None) -> PaydarPaths:
    if home:
        return PaydarPaths(Path(home).expanduser().resolve())
    env_home = os.environ.get("PAYDAR_HOME")
    if env_home:
        return PaydarPaths(Path(env_home).expanduser().resolve())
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


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="paydar", description="Paydar local encrypted finance CLI"
    )
    parser.add_argument("--home", default=None, help="Path to PAYDAR_HOME directory")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize a new encrypted vault")
    p_init.add_argument("--home", default=None, help="Path to PAYDAR_HOME directory")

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
            "credit_card",
            "loan",
            "mortgage",
        ],
        help="Account type",
    )
    p_acc_add.add_argument("--last4", default=None, help="Last 4 digits of account number")
    p_acc_add.add_argument("--label", required=True, help="Display label")
    p_acc_add.add_argument("--home", default=None, help="Path to PAYDAR_HOME directory")

    p_acc_list = acc_sub.add_parser("list", help="List accounts")
    p_acc_list.add_argument("--home", default=None, help="Path to PAYDAR_HOME directory")

    p_import = sub.add_parser("import", help="Scan and import statement files from Inbox")
    p_import.add_argument("--mode", choices=["retain", "absorb"], default="retain")
    p_import.add_argument("--auto-create-accounts", action="store_true")
    p_import.add_argument("--profiles-dir", default=None, help="Override CSV profiles directory")
    p_import.add_argument("--home", default=None, help="Path to PAYDAR_HOME directory")

    p_report = sub.add_parser("report", help="Print Safe-to-Spend and cash-flow summary")
    p_report.add_argument(
        "--show-amounts",
        action="store_true",
        help="Show dollar amounts (redacted by default)",
    )
    p_report.add_argument("--home", default=None, help="Path to PAYDAR_HOME directory")

    p_serve = sub.add_parser("serve", help="Run local FastAPI server (loopback only)")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=3000)
    p_serve.add_argument("--profiles-dir", default=None, help="Override CSV profiles directory")
    p_serve.add_argument("--home", default=None, help="Path to PAYDAR_HOME directory")

    p_doctor = sub.add_parser("doctor", help="Run environment and vault safety diagnostics")
    p_doctor.add_argument("--home", default=None, help="Path to PAYDAR_HOME directory")

    p_openapi = sub.add_parser("openapi", help="Print the /api/v1 OpenAPI contract as JSON")
    p_openapi.add_argument("--home", default=None, help="Path to PAYDAR_HOME directory")

    p_backup = sub.add_parser("backup", help="Create a verified encrypted vault backup")
    p_backup.add_argument("--dest", default=None, help="Destination directory for backup folder")
    p_backup.add_argument("--home", default=None, help="Path to PAYDAR_HOME directory")

    p_restore = sub.add_parser("restore", help="Verify and restore an encrypted vault backup")
    p_restore.add_argument("backup_dir", help="Path to backup directory containing manifest.json")
    p_restore.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace an existing vault in the target home directory",
    )
    p_restore.add_argument("--home", default=None, help="Path to PAYDAR_HOME directory")

    p_audit = sub.add_parser("audit-verify", help="Verify the SHA-256 hash-chained audit log")
    p_audit.add_argument("--home", default=None, help="Path to PAYDAR_HOME directory")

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
        acct_class = "liability" if args.account_type in _LIABILITY_TYPES else "asset"
        with vault.write() as conn:
            acct = Repos(conn).create_account(
                NewAccount(
                    display_label=args.label,
                    institution_key=args.institution,
                    account_class=acct_class,
                    account_type=args.account_type,
                    last4=args.last4,
                    include_in_sts=acct_class == "asset",
                )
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
    app = create_app(paths, profiles_dir=profiles_dir)
    # Two entry points (launcher vs venv) once pointed at different homes; always say which one.
    vault_state = "existing vault" if paths.enc_db_path.exists() else "no vault yet"
    print(f"Paydar home: {paths.root} ({vault_state})")
    print(f"Drop statements into: {paths.inbox}")
    print(f"Open: http://{args.host}:{args.port}")
    # access_log off: request URLs carry search terms and ids that bypass the PII log allowlist.
    uvicorn.run(app, host=args.host, port=args.port, access_log=False)
    return 0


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
    }
    handler = handlers.get(str(args.command))
    return handler() if handler is not None else 1


if __name__ == "__main__":
    raise SystemExit(main())
