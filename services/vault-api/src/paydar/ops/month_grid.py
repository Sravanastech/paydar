"""Fill a one-sheet monthly grid workbook (labels in column A, months like ``Jan-26`` across).

Standard library only: an .xlsx file is a zip of XML parts, and only the first sheet's XML
changes. Values are written as plain numbers, never formulas or text, so nothing written
here can run as a formula when the workbook opens.
"""

from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from datetime import date, datetime

_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_M = f"{{{_NS}}}"
ET.register_namespace("", _NS)
ET.register_namespace("r", _REL_NS)

_MONTH = re.compile(r"^[A-Za-z]{3}-\d{2}$")
_REF = re.compile(r"^([A-Z]+)(\d+)$")
_SHEET = "xl/worksheets/sheet1.xml"


class GridError(ValueError):
    """The workbook is not a grid this module can fill safely."""


@dataclass(frozen=True, slots=True)
class Grid:
    """Where things are: month columns (letter to month) and row labels (lower case to row)."""

    months: dict[str, date]
    rows: dict[str, int]
    sections: dict[str, int]


def _col_index(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n


def _col_of(cell: ET.Element) -> str:
    match = _REF.match(cell.get("r", ""))
    return match.group(1) if match is not None else "A"


def _text(cell: ET.Element) -> str:
    v = cell.find(f"{_M}v")
    if cell.get("t") in {"str", "inlineStr"}:
        if v is not None:
            return v.text or ""
        return "".join(t.text or "" for t in cell.iter(f"{_M}t"))
    return ""


def _load(data: bytes) -> tuple[zipfile.ZipFile, ET.Element]:
    try:
        book = zipfile.ZipFile(io.BytesIO(data))
        sheet = ET.fromstring(book.read(_SHEET))  # noqa: S314  (the owner's own template)
    except (zipfile.BadZipFile, KeyError, ET.ParseError) as exc:
        msg = "not a workbook with a first sheet"
        raise GridError(msg) from exc
    if any(True for _ in sheet.iter(f"{_M}f")):
        msg = "the template has formulas; fill it by hand or remove them"
        raise GridError(msg)
    if "xl/sharedStrings.xml" in book.namelist():
        msg = "the template keeps text in shared strings; save it again from the template app"
        raise GridError(msg)
    return book, sheet


def read_grid(data: bytes) -> Grid:
    """Month columns, labelled rows and section headers (labels ending in ACCOUNTS)."""
    _, sheet = _load(data)
    months: dict[str, date] = {}
    rows: dict[str, int] = {}
    sections: dict[str, int] = {}
    for row in sheet.iter(f"{_M}row"):
        raw = row.get("r", "0")
        if not raw.isdigit():
            msg = "The sheet has a row with a broken row number."
            raise GridError(msg)
        r = int(raw)
        for cell in row.iter(f"{_M}c"):
            match = _REF.match(cell.get("r", ""))
            text = _text(cell).strip()
            if match is None or not text:
                continue
            col = match.group(1)
            if _MONTH.match(text):
                months[col] = datetime.strptime(text, "%b-%y").date()
            elif col == "A":
                key = text.lower()
                (sections if text.isupper() and text.endswith("ACCOUNTS") else rows)[key] = r
    if not months:
        msg = "no month columns like Jan-26 found"
        raise GridError(msg)
    return Grid(months=months, rows=rows, sections=sections)


def _row(sheet_data: ET.Element, r: int) -> ET.Element:
    for row in sheet_data.iter(f"{_M}row"):
        if int(row.get("r", "0")) == r:
            return row
    msg = f"row {r} missing"
    raise GridError(msg)


def _insert_row(sheet_data: ET.Element, after: int, label: str) -> int:
    """New row ``after + 1`` labelled ``label``; rows below move down one."""
    rows = list(sheet_data.iter(f"{_M}row"))
    for row in sorted(rows, key=lambda x: -int(x.get("r", "0"))):
        r = int(row.get("r", "0"))
        if r <= after:
            continue
        row.set("r", str(r + 1))
        for cell in row.iter(f"{_M}c"):
            m = _REF.match(cell.get("r", ""))
            if m is not None:
                cell.set("r", f"{m.group(1)}{r + 1}")
    new = ET.Element(f"{_M}row", {"r": str(after + 1)})
    cell = ET.SubElement(new, f"{_M}c", {"r": f"A{after + 1}", "t": "str"})
    ET.SubElement(cell, f"{_M}v").text = label
    above = _row(sheet_data, after)
    sheet_data.insert(list(sheet_data).index(above) + 1, new)
    return after + 1


def _set_number(row: ET.Element, col: str, cents: int) -> None:
    ref = f"{col}{row.get('r')}"
    cells = list(row.iter(f"{_M}c"))
    cell = next((c for c in cells if c.get("r") == ref), None)
    if cell is None:
        cell = ET.Element(f"{_M}c", {"r": ref})
        later = [i for i, c in enumerate(row) if _col_index(_col_of(c)) > _col_index(col)]
        row.insert(later[0] if later else len(row), cell)
    for child in list(cell):
        cell.remove(child)
    cell.attrib.pop("t", None)
    sign = "-" if cents < 0 else ""
    whole, part = divmod(abs(cents), 100)
    ET.SubElement(cell, f"{_M}v").text = f"{sign}{whole}.{part:02d}"


def fill_grid(
    data: bytes,
    values: dict[str, dict[date, int]],
    *,
    add_rows: dict[str, str] | None = None,
) -> bytes:
    """A copy of the workbook with ``values`` (row label to month to cents) written in.

    ``add_rows`` maps a new row label to the section it is added at the end of, when the
    template does not have that row yet. Months with no value keep the template's cell.
    """
    book, sheet = _load(data)
    sheet_data = sheet.find(f"{_M}sheetData")
    if sheet_data is None:
        msg = "sheet has no data"
        raise GridError(msg)
    grid = read_grid(data)
    rows = dict(grid.rows)
    for label, section in (add_rows or {}).items():
        if label.lower() in rows:
            continue
        start = grid.sections.get(section.lower())
        if start is None:
            msg = f"no {section} section to add {label} to"
            raise GridError(msg)
        later_sections = [r for r in grid.sections.values() if r > start]
        end = min(later_sections) if later_sections else None
        inside = [r for r in rows.values() if r > start and (end is None or r < end)]
        after = max(inside, default=start)
        new_r = _insert_row(sheet_data, after, label)
        rows = {k: (r + 1 if r > after else r) for k, r in rows.items()}
        grid.sections.update({k: r + 1 for k, r in grid.sections.items() if r > after})
        rows[label.lower()] = new_r
    by_month = {month: col for col, month in grid.months.items()}
    for label, months in values.items():
        r = rows.get(label.lower())
        if r is None:
            continue
        row = _row(sheet_data, r)
        for month, cents in months.items():
            col = by_month.get(month.replace(day=1))
            if col is not None:
                _set_number(row, col, cents)
    last_row = max(int(row.get("r", "0")) for row in sheet_data.iter(f"{_M}row"))
    last_col = max(grid.months, key=_col_index)
    span = f"A1:{last_col}{last_row}"
    dim = sheet.find(f"{_M}dimension")
    if dim is not None:
        dim.set("ref", span)
    for ignored in sheet.iter(f"{_M}ignoredError"):
        ignored.set("sqref", span)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as new_book:
        for info in book.infolist():
            body = book.read(info.filename)
            if info.filename == _SHEET:
                body = ET.tostring(sheet, xml_declaration=True, encoding="UTF-8")
            new_book.writestr(info, body)
    return out.getvalue()
