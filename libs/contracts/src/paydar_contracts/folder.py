"""Paydar folder layout constants and path helper (ADR-19, ADR-20)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

INBOX_DIR = "Inbox"
NEEDS_ATTENTION_DIR = "Needs Attention"
VAULT_DIR = "Vault"
BACKUPS_DIR = "Backups"
EXPORTS_DIR = "Exports"
SYSTEM_DIR = "System"

VAULT_DB_NAME = "vault.db"
VAULT_ENC_NAME = "vault.db.enc"
KEYFILE_NAME = "vault.keyfile.json"
STATE_NAME = "vault.state.json"


@dataclass(frozen=True, slots=True)
class PaydarPaths:
    """All operational paths under a single runtime-independent PAYDAR_HOME root."""

    root: Path

    @property
    def inbox(self) -> Path:
        return self.root / INBOX_DIR

    @property
    def needs_attention(self) -> Path:
        return self.root / NEEDS_ATTENTION_DIR

    @property
    def vault_dir(self) -> Path:
        return self.root / VAULT_DIR

    @property
    def db_path(self) -> Path:
        return self.vault_dir / VAULT_DB_NAME

    @property
    def enc_db_path(self) -> Path:
        return self.vault_dir / VAULT_ENC_NAME

    @property
    def keyfile_path(self) -> Path:
        return self.vault_dir / KEYFILE_NAME

    @property
    def state_path(self) -> Path:
        return self.vault_dir / STATE_NAME

    @property
    def backups(self) -> Path:
        return self.root / BACKUPS_DIR

    @property
    def exports(self) -> Path:
        return self.root / EXPORTS_DIR

    @property
    def system(self) -> Path:
        return self.root / SYSTEM_DIR

    @property
    def logs(self) -> Path:
        return self.system / "logs"

    def ensure_layout(self) -> None:
        """Create the standard Paydar folder tree with restrictive permissions."""
        for directory in (
            self.root,
            self.inbox,
            self.needs_attention,
            self.vault_dir,
            self.backups,
            self.exports,
            self.system,
            self.logs,
        ):
            directory.mkdir(parents=True, exist_ok=True)
            directory.chmod(0o700)
