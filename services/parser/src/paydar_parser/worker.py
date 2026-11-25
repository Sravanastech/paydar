"""Isolated parser worker entrypoint."""

from __future__ import annotations

import csv
import hashlib
import io
from pathlib import Path

from paydar_contracts.parse import ParseError, ParseResult

from paydar_parser.csv_profiles import load_profiles, parse_csv
from paydar_parser.ofx import parse_ofx
from paydar_parser.pdf_parser import (
    PdfNoStatementError,
    PdfPasswordInvalid,
    PdfPasswordRequired,
    parse_pdf,
)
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


def _parse_pdf_bytes(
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
    except (ValueError, KeyError):
        if encrypted and password is None:
            return ParseError(job_id=job_id, error_code="needs_password")
        return ParseError(job_id=job_id, error_code="parse_failed")


def parse_file(  # noqa: PLR0913
    path: Path,
    *,
    job_id: str,
    expected_sha256: str | None = None,
    profiles_dir: Path | None = None,
    max_bytes: int = 25 * 1024 * 1024,
    password: str | None = None,
) -> ParseResult | ParseError:
    """Validate and parse a statement file in isolation."""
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
