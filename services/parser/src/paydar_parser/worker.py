"""Parser worker: every statement file is parsed in a locked-down child process.

The child gets no vault key and no inherited environment, cannot open network connections
or write files (macOS sandbox-exec), and runs under CPU, memory and wall-clock limits. It
returns only a ParseResult/ParseError as JSON, which the parent re-validates.
"""

from __future__ import annotations

import contextlib
import csv
import hashlib
import io
import json
import shutil
import subprocess
import sys
from pathlib import Path

from paydar_contracts.parse import ParseError, ParseResult

from paydar_parser.csv_profiles import load_profiles, parse_csv
from paydar_parser.ofx import parse_ofx
from paydar_parser.pdf_parser import (
    PdfNoStatementError,
    PdfPasswordInvalid,
    PdfPasswordRequired,
    PdfTooManyPages,
    parse_pdf,
)
from paydar_parser.shape import pdf_shape
from paydar_parser.sniff import detect_format, pdf_is_encrypted

_DEFAULT_PROFILES_DIR = Path(__file__).resolve().parents[2] / "profiles"
_SNIFF_HEAD_BYTES = 4096


def _extract_csv_header(data: bytes) -> list[str]:
    text = data.decode("utf-8-sig", errors="replace")
    for line in text.splitlines():
        if line.strip():
            rows = list(csv.reader(io.StringIO(line)))
            return rows[0] if rows else []
    return []


def _read_checked_bytes(
    path: Path,
    *,
    job_id: str,
    expected_sha256: str | None,
    max_bytes: int,
) -> tuple[bytes, str] | ParseError:
    if path.is_symlink():
        return ParseError(job_id=job_id, error_code="symlink_refused")
    if not path.exists() or not path.is_file():
        return ParseError(job_id=job_id, error_code="not_found")
    if path.stat().st_size > max_bytes:
        return ParseError(job_id=job_id, error_code="oversize")

    data = path.read_bytes()
    if len(data) > max_bytes:
        return ParseError(job_id=job_id, error_code="oversize")

    actual_sha256 = hashlib.sha256(data).hexdigest()
    if expected_sha256 is not None and actual_sha256 != expected_sha256.lower():
        return ParseError(job_id=job_id, error_code="hash_mismatch")
    return data, actual_sha256


def _parse_csv_bytes(
    data: bytes,
    path: Path,
    *,
    job_id: str,
    file_sha256: str,
    profiles_dir: Path,
) -> ParseResult | ParseError:
    try:
        registry = load_profiles(profiles_dir)
        header = _extract_csv_header(data)
        profile = registry.match(header, str(path))
        if profile is None:
            return ParseError(job_id=job_id, error_code="no_parser")
        return parse_csv(data, profile, job_id=job_id, file_sha256=file_sha256)
    except (ValueError, KeyError):
        return ParseError(job_id=job_id, error_code="parse_failed")


def _parse_pdf_bytes(  # noqa: PLR0911 - one return per parser outcome
    data: bytes,
    *,
    job_id: str,
    file_sha256: str,
    password: str | None,
) -> ParseResult | ParseError:
    encrypted = pdf_is_encrypted(data)
    try:
        return parse_pdf(data, job_id=job_id, file_sha256=file_sha256, password=password)
    except PdfPasswordRequired:
        return ParseError(job_id=job_id, error_code="needs_password")
    except PdfPasswordInvalid:
        return ParseError(job_id=job_id, error_code="parse_failed")
    except PdfNoStatementError:
        return ParseError(job_id=job_id, error_code="no_parser")
    except PdfTooManyPages:
        return ParseError(job_id=job_id, error_code="rejected_limits")
    except (ValueError, KeyError):
        if encrypted and password is None:
            return ParseError(job_id=job_id, error_code="needs_password")
        return ParseError(job_id=job_id, error_code="parse_failed")


def parse_file_in_process(  # noqa: PLR0913
    path: Path,
    *,
    job_id: str,
    expected_sha256: str | None = None,
    profiles_dir: Path | None = None,
    max_bytes: int = 25 * 1024 * 1024,
    password: str | None = None,
) -> ParseResult | ParseError:
    """Validate and parse a statement file in this process. Only the sandbox child calls this."""
    checked = _read_checked_bytes(
        path,
        job_id=job_id,
        expected_sha256=expected_sha256,
        max_bytes=max_bytes,
    )
    if isinstance(checked, ParseError):
        return checked
    data, actual_sha256 = checked

    fmt = detect_format(data[:_SNIFF_HEAD_BYTES], path.name)
    if fmt == "pdf":
        return _parse_pdf_bytes(
            data,
            job_id=job_id,
            file_sha256=actual_sha256,
            password=password,
        )
    if fmt == "unknown":
        return ParseError(job_id=job_id, error_code="unsupported_type")
    if fmt == "ofx":
        try:
            return parse_ofx(
                data,
                job_id=job_id,
                file_sha256=actual_sha256,
                name_hint=path.name,
            )
        except (ValueError, KeyError):
            return ParseError(job_id=job_id, error_code="parse_failed")

    resolved_profiles_dir = profiles_dir if profiles_dir is not None else _DEFAULT_PROFILES_DIR
    return _parse_csv_bytes(
        data,
        path,
        job_id=job_id,
        file_sha256=actual_sha256,
        profiles_dir=resolved_profiles_dir,
    )


_TIMEOUT_S = 120.0
_CPU_LIMIT_S = 120
_MEMORY_LIMIT_BYTES = 2 * 1024 * 1024 * 1024
_MAX_OUTPUT_BYTES = 64 * 1024 * 1024
_SANDBOX_EXEC = "/usr/bin/sandbox-exec"
# Reads stay allowed (Python must load its libraries); network and every file write are denied.
_SANDBOX_PROFILE = """(version 1)
(allow default)
(deny network*)
(deny file-write*)
(allow file-write-data (literal "/dev/null"))
"""


def sandbox_prefix() -> list[str]:
    """The OS sandbox wrapper for the child, or [] where none is available."""
    if sys.platform == "darwin" and shutil.which(_SANDBOX_EXEC):
        return [_SANDBOX_EXEC, "-p", _SANDBOX_PROFILE]
    return []


def child_argv() -> list[str]:
    # -I: ignore PYTHON* env vars, user site and cwd on sys.path. -B: no .pyc writes.
    return [*sandbox_prefix(), sys.executable, "-I", "-B", "-m", "paydar_parser.worker"]


def run_child(
    argv: list[str], request: dict[str, object], *, job_id: str, timeout_s: float
) -> ParseResult | ParseError:
    """Run one child with an empty environment; anything but a valid result is an error."""
    try:
        proc = subprocess.run(  # noqa: S603  (argv is fixed, never user input)
            argv,
            input=json.dumps(request).encode("utf-8"),
            capture_output=True,
            env={},
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return ParseError(job_id=job_id, error_code="rejected_limits")
    except OSError:
        return ParseError(job_id=job_id, error_code="internal_error")
    # stderr is dropped unread: library messages there can quote statement text.
    if proc.returncode != 0 or len(proc.stdout) > _MAX_OUTPUT_BYTES:
        return ParseError(
            job_id=job_id, error_code="rejected_limits" if proc.returncode < 0 else "internal_error"
        )
    try:
        envelope = json.loads(proc.stdout)
        if "result" in envelope:
            out: ParseResult | ParseError = ParseResult.model_validate(envelope["result"])
        else:
            out = ParseError.model_validate(envelope["error"])
    except (ValueError, KeyError, TypeError):
        return ParseError(job_id=job_id, error_code="internal_error")
    if out.job_id != job_id:
        return ParseError(job_id=job_id, error_code="internal_error")
    return out


def parse_file(  # noqa: PLR0913
    path: Path,
    *,
    job_id: str,
    expected_sha256: str | None = None,
    profiles_dir: Path | None = None,
    max_bytes: int = 25 * 1024 * 1024,
    password: str | None = None,
) -> ParseResult | ParseError:
    """Validate and parse a statement file in a sandboxed child process."""
    request: dict[str, object] = {
        "path": str(path.absolute()),
        "job_id": job_id,
        "expected_sha256": expected_sha256,
        "profiles_dir": str(profiles_dir.resolve()) if profiles_dir is not None else None,
        "max_bytes": max_bytes,
        "password": password,  # over stdin only, never argv or env
    }
    return run_child(child_argv(), request, job_id=job_id, timeout_s=_TIMEOUT_S)


class ShapeError(Exception):
    """The file could not be shaped; the message is an error code, never file text."""


def _shape_in_process(path: Path, max_bytes: int) -> list[str]:
    checked = _read_checked_bytes(path, job_id="shape", expected_sha256=None, max_bytes=max_bytes)
    if isinstance(checked, ParseError):
        raise ShapeError(checked.error_code)
    data, _ = checked
    if detect_format(data, path.name) != "pdf":
        raise ShapeError("not_pdf")
    if pdf_is_encrypted(data):
        raise ShapeError("needs_password")
    return pdf_shape(data)


def shape_file(path: Path, *, max_bytes: int = 25 * 1024 * 1024) -> list[str]:
    """Redacted layout of a PDF, read in the same sandboxed child as parsing."""
    request = {"mode": "shape", "path": str(path.absolute()), "max_bytes": max_bytes}
    try:
        proc = subprocess.run(  # noqa: S603  (argv is fixed, never user input)
            child_argv(),
            input=json.dumps(request).encode("utf-8"),
            capture_output=True,
            env={},
            timeout=_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ShapeError("rejected_limits") from exc
    if proc.returncode != 0 or len(proc.stdout) > _MAX_OUTPUT_BYTES:
        raise ShapeError("internal_error")
    envelope = json.loads(proc.stdout)
    if "error" in envelope:
        raise ShapeError(str(envelope["error"]))
    return [str(line) for line in envelope["shape"]]


def _apply_limits() -> None:
    import resource  # noqa: PLC0415  (POSIX only; the child is the only user)

    resource.setrlimit(resource.RLIMIT_CPU, (_CPU_LIMIT_S, _CPU_LIMIT_S))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    # macOS does not enforce address-space limits; best effort there, enforced on Linux.
    with contextlib.suppress(ValueError, OSError):
        resource.setrlimit(resource.RLIMIT_AS, (_MEMORY_LIMIT_BYTES, _MEMORY_LIMIT_BYTES))


def _child_main() -> int:
    _apply_limits()
    req = json.loads(sys.stdin.buffer.read())
    if req.get("mode") == "shape":
        try:
            body: dict[str, object] = {
                "shape": _shape_in_process(Path(req["path"]), int(req["max_bytes"]))
            }
        except ShapeError as exc:
            body = {"error": str(exc)}
        except PdfTooManyPages:
            body = {"error": "rejected_limits"}
        except Exception:
            body = {"error": "parse_failed"}
        sys.stdout.buffer.write(json.dumps(body).encode("utf-8"))
        return 0
    job_id = str(req["job_id"])
    try:
        out = parse_file_in_process(
            Path(req["path"]),
            job_id=job_id,
            expected_sha256=req["expected_sha256"],
            profiles_dir=Path(req["profiles_dir"]) if req["profiles_dir"] else None,
            max_bytes=int(req["max_bytes"]),
            password=req["password"],
        )
    except Exception:
        out = ParseError(job_id=job_id, error_code="parse_failed")
    key = "result" if isinstance(out, ParseResult) else "error"
    sys.stdout.buffer.write(json.dumps({key: out.model_dump(mode="json")}).encode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(_child_main())
