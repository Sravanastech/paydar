"""The parser child: no inherited secrets, no network, no writes, hard limits."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from paydar_contracts.parse import ParseError, ParseResult
from paydar_parser import worker

_CSV = b"Date,Description,Amount\n2026-07-01,COFFEE,-4.50\n"

needs_sandbox = pytest.mark.skipif(
    not worker.sandbox_prefix(), reason="OS sandbox (macOS sandbox-exec) not available"
)


def _probe(code: str) -> subprocess.CompletedProcess[bytes]:
    """Run Python code exactly as the parser child runs (same sandbox, empty env)."""
    argv = [*worker.sandbox_prefix(), sys.executable, "-I", "-B", "-c", code]
    return subprocess.run(argv, capture_output=True, env={}, timeout=60, check=False)


def test_sandboxed_parse_matches_in_process(tmp_path: Path) -> None:
    f = tmp_path / "s.csv"
    f.write_bytes(_CSV)
    inside = worker.parse_file_in_process(f, job_id="j1")
    outside = worker.parse_file(f, job_id="j1")
    assert outside == inside


def test_child_gets_empty_env_and_password_only_on_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    def fake_run(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[bytes]:
        seen.update(kw, argv=argv)
        return subprocess.CompletedProcess(
            argv, 0, b'{"error": {"job_id": "j", "error_code": "no_parser"}}'
        )

    monkeypatch.setenv("PAYDAR_FAKE_SECRET", "do-not-leak")
    monkeypatch.setattr(worker.subprocess, "run", fake_run)
    out = worker.parse_file(tmp_path / "x.pdf", job_id="j", password="hunter2-pdf")  # noqa: S106
    assert out == ParseError(job_id="j", error_code="no_parser")
    assert seen["env"] == {}
    assert "hunter2-pdf" not in " ".join(seen["argv"])
    assert b"hunter2-pdf" in seen["input"]


@needs_sandbox
def test_child_cannot_open_network() -> None:
    proc = _probe(
        "import socket\n"
        "try:\n"
        "    socket.create_connection(('127.0.0.1', 9), timeout=2)\n"
        "except PermissionError:\n"
        "    print('denied')\n"
        "except OSError as e:\n"
        "    print('reached', type(e).__name__)\n"
    )
    assert proc.stdout.strip() == b"denied"


@needs_sandbox
def test_child_cannot_write_files(tmp_path: Path) -> None:
    target = tmp_path / "planted.txt"
    proc = _probe(
        f"try:\n    open({str(target)!r}, 'w').write('x')\nexcept PermissionError:\n    print('denied')\n"
    )
    assert proc.stdout.strip() == b"denied"
    assert not target.exists()


def test_slow_child_is_killed_as_rejected_limits() -> None:
    argv = [sys.executable, "-I", "-c", "import time; time.sleep(30)"]
    out = worker.run_child(argv, {}, job_id="j", timeout_s=0.5)
    assert out == ParseError(job_id="j", error_code="rejected_limits")


@pytest.mark.parametrize(
    "stdout",
    [
        "not json",
        '{"result": {"job_id": "j", "unexpected": 1}}',
        '{"error": {"job_id": "other", "error_code": "no_parser"}}',
    ],
)
def test_bad_child_output_is_internal_error(stdout: str) -> None:
    argv = [sys.executable, "-I", "-c", f"import sys; sys.stdout.write({stdout!r})"]
    out = worker.run_child(argv, {}, job_id="j", timeout_s=30)
    assert out == ParseError(job_id="j", error_code="internal_error")


def test_crashing_child_is_internal_error() -> None:
    argv = [sys.executable, "-I", "-c", "raise SystemExit(3)"]
    out = worker.run_child(argv, {}, job_id="j", timeout_s=30)
    assert out == ParseError(job_id="j", error_code="internal_error")


def test_parse_result_round_trips(tmp_path: Path) -> None:
    f = tmp_path / "s.csv"
    f.write_bytes(_CSV)
    out = worker.parse_file(f, job_id="j2")
    assert isinstance(out, (ParseResult, ParseError))
    assert out.job_id == "j2"


def _many_pages(n: int) -> bytes:
    import io  # noqa: PLC0415

    from reportlab.pdfgen import canvas  # noqa: PLC0415

    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    for i in range(n):
        c.drawString(50, 750, f"page {i}")
        c.showPage()
    c.save()
    return buf.getvalue()


def test_a_pdf_with_too_many_pages_is_refused_before_reading(tmp_path: Path) -> None:
    from paydar_parser.pdf_parser import MAX_PAGES  # noqa: PLC0415
    from paydar_parser.worker import ShapeError, parse_file, shape_file  # noqa: PLC0415

    big = tmp_path / "big.pdf"
    big.write_bytes(_many_pages(MAX_PAGES + 1))
    out = parse_file(big, job_id="j1")
    assert getattr(out, "error_code", None) == "rejected_limits"
    with pytest.raises(ShapeError, match="rejected_limits"):
        shape_file(big)
