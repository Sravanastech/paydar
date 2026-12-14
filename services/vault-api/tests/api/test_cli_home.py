"""PAYDAR_HOME resolution: bare `paydar` must agree with the scripts/paydar wrapper."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest
from paydar.api import cli
from paydar_contracts.folder import PaydarPaths


def test_checkout_default_matches_wrapper_default() -> None:
    repo = Path(cli.__file__).resolve().parents[5]
    assert (repo / "scripts" / "paydar").is_file()
    # scripts/paydar: DEFAULT_HOME="$(cd "$PAYDAR_REPO/../.." && pwd)/Paydar-Home"
    assert cli._CHECKOUT_DEFAULT_HOME == repo.parent.parent / "Paydar-Home"


def test_resolve_uses_checkout_home_when_present(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    checkout_home = tmp_path / "Paydar-Home"
    checkout_home.mkdir()
    monkeypatch.delenv("PAYDAR_HOME", raising=False)
    monkeypatch.setattr(cli, "_CHECKOUT_DEFAULT_HOME", checkout_home)
    assert cli._resolve_paths(None).root == checkout_home.resolve()


def test_resolve_falls_back_to_user_home_when_checkout_home_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("PAYDAR_HOME", raising=False)
    monkeypatch.setattr(cli, "_CHECKOUT_DEFAULT_HOME", tmp_path / "missing")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert cli._resolve_paths(None).root == (tmp_path / "Paydar").resolve()


def test_env_and_flag_still_win(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    checkout_home = tmp_path / "Paydar-Home"
    checkout_home.mkdir()
    monkeypatch.setattr(cli, "_CHECKOUT_DEFAULT_HOME", checkout_home)
    monkeypatch.setenv("PAYDAR_HOME", str(tmp_path / "env"))
    assert cli._resolve_paths(None).root == (tmp_path / "env").resolve()
    assert cli._resolve_paths(str(tmp_path / "flag")).root == (tmp_path / "flag").resolve()


@pytest.mark.parametrize(
    "cmd",
    [["init"], ["accounts", "list"], ["serve"], ["audit-imports"], ["reimport"], ["backup"]],
)
def test_home_before_or_after_the_command_both_work(cmd: list[str]) -> None:
    parser = cli._build_parser()
    assert parser.parse_args(["--home", "/x", *cmd]).home == "/x"
    assert parser.parse_args([*cmd, "--home", "/y"]).home == "/y"
    assert parser.parse_args(cmd).home is None


def test_private_exports_are_owner_only(tmp_path: Path) -> None:

    paths = PaydarPaths(tmp_path / "home")
    report = cli._write_private_export(paths, "import-audit", "amounts here\n")
    assert stat.S_IMODE(report.stat().st_mode) == 0o600
    assert stat.S_IMODE(paths.exports.stat().st_mode) == 0o700
    assert report.read_text(encoding="utf-8") == "amounts here\n"


def test_two_exports_in_the_same_second_both_survive(tmp_path: Path) -> None:
    paths = PaydarPaths(tmp_path / "home")
    a = cli._write_private_export(paths, "x", "1", stamp="20261214-000000")
    b = cli._write_private_export(paths, "x", "2", stamp="20261214-000000")
    assert a != b and a.read_text(encoding="utf-8") == "1" and b.read_text(encoding="utf-8") == "2"


def test_confirm_without_a_terminal_means_no(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_input(_prompt: str) -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", no_input)
    assert cli._confirm("ok? ") is False


class _Resp:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def read(self) -> bytes:
        return self._body


@pytest.mark.parametrize(
    ("body", "running"),
    [(b'{"unlocked": false}', True), (b'{"other": 1}', False), (b"<html>", False)],
)
def test_server_probe_recognises_only_paydar(
    monkeypatch: pytest.MonkeyPatch, body: bytes, running: bool
) -> None:
    monkeypatch.setattr(cli.urllib.request, "urlopen", lambda *_a, **_k: _Resp(body))
    assert cli._server_running(3000) is running


def test_server_probe_with_nothing_listening(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*_a: object, **_k: object) -> _Resp:
        raise ConnectionRefusedError

    monkeypatch.setattr(cli.urllib.request, "urlopen", refused)
    assert cli._server_running(3000) is False


def test_checkout_default_home_only_from_a_source_checkout() -> None:
    assert cli._IN_CHECKOUT is True
    assert cli._CHECKOUT_DEFAULT_HOME is not None
    assert cli._CHECKOUT_DEFAULT_HOME.name == "Paydar-Home"
