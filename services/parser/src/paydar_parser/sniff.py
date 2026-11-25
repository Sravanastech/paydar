"""Format sniffing and bounded encrypted-PDF detection."""

from __future__ import annotations

import csv
import io
import re
from typing import Literal

DetectedFormat = Literal["ofx", "csv", "pdf", "unknown"]

_PDF_MAGIC = b"%PDF-"
_PDF_MAGIC_SCAN_BYTES = 1024
_TRAILER_SCAN_BYTES = 65536
_MIN_CSV_FIELDS = 2
_ENCRYPT_RE = re.compile(rb"/Encrypt(?![A-Za-z0-9_])")
_OFX_MARKERS = ("OFXHEADER:", "<?OFX", "<OFX>", "<OFX ")


def _looks_like_csv(text: str, name_hint: str) -> bool:
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines or lines[0].lstrip().startswith(("<", "{", "[")):
        return False
    if name_hint.lower().endswith(".csv"):
        return True
    if len(lines) < _MIN_CSV_FIELDS:
        return False
    try:
        rows = list(csv.reader(io.StringIO("\n".join(lines[:5]))))
    except csv.Error:
        return False
    col_count = len(rows[0]) if rows else 0
    return (
        len(rows) >= _MIN_CSV_FIELDS
        and col_count >= _MIN_CSV_FIELDS
        and all(len(r) == col_count for r in rows[1:])
    )


def detect_format(head: bytes, name_hint: str) -> DetectedFormat:
    """Detect statement file format from leading bytes and filename hint."""
    if not head:
        return "unknown"

    if _PDF_MAGIC in head[:_PDF_MAGIC_SCAN_BYTES]:
        return "pdf"

    if b"\x00" in head:
        return "unknown"

    text = head.decode("utf-8-sig", errors="ignore")
    upper = text.upper()
    if any(marker in upper for marker in _OFX_MARKERS):
        return "ofx"

    if _looks_like_csv(text, name_hint):
        return "csv"

    return "unknown"


def pdf_is_encrypted(data: bytes) -> bool:
    """Bounded trailer scan for `/Encrypt` without a PDF parsing library."""
    if _PDF_MAGIC not in data[:_PDF_MAGIC_SCAN_BYTES]:
        return False
    tail = data[-_TRAILER_SCAN_BYTES:]
    return _ENCRYPT_RE.search(tail) is not None
