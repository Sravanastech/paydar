"""Filling a monthly grid workbook: numbers land in the right cells, nothing else changes."""

from __future__ import annotations

import io
import xml.etree.ElementTree as ET
import zipfile
from datetime import date

import pytest
from paydar.ops.month_grid import GridError, fill_grid, read_grid

_M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_MONTHS = ["Jan-26", "Feb-26", "Mar-26"]
_COLS = "CDE"
_LABELS = {
    3: "INCOME ACCOUNTS",
    4: "Checking",
    5: "Savings",
    6: "EXPENSE ACCOUNTS",
    7: "Credit card",
    8: "Car loan",
}


def _cell(ref: str, text: str = "") -> str:
    return f'<c r="{ref}" t="str"><v>{text}</v></c>'


def _template(formula: bool = False) -> bytes:
    rows = ['<row r="1">' + _cell("A1", "SaveTrack template - one balance per month") + "</row>"]
    for r, label in _LABELS.items():
        cells = [_cell(f"A{r}", label), _cell(f"B{r}")]
        heads = _MONTHS if r == 3 else [""] * 3
        cells += [_cell(f"{c}{r}", h) for c, h in zip(_COLS, heads, strict=True)]
        rows.append(f'<row r="{r}">' + "".join(cells) + "</row>")
    if formula:
        rows.append('<row r="9"><c r="C9"><f>SUM(C4:C5)</f></c></row>')
    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<dimension ref="A1:E8"/><sheetData>' + "".join(rows) + "</sheetData>"
        '<ignoredErrors><ignoredError numberStoredAsText="1" sqref="A1:E8"/></ignoredErrors>'
        "</worksheet>"
    )
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as book:
        book.writestr("xl/workbook.xml", "<workbook/>")
        book.writestr("xl/worksheets/sheet1.xml", sheet)
    return out.getvalue()


def _cells(data: bytes) -> dict[str, tuple[str | None, str]]:
    sheet = ET.fromstring(zipfile.ZipFile(io.BytesIO(data)).read("xl/worksheets/sheet1.xml"))  # noqa: S314
    out = {}
    for c in sheet.iter(f"{_M}c"):
        v = c.find(f"{_M}v")
        out[c.get("r", "")] = (c.get("t"), (v.text or "") if v is not None else "")
    return out


def test_reads_months_rows_and_sections() -> None:
    grid = read_grid(_template())
    assert grid.months == {"C": date(2026, 1, 1), "D": date(2026, 2, 1), "E": date(2026, 3, 1)}
    assert grid.rows["checking"] == 4
    assert grid.sections == {"income accounts": 3, "expense accounts": 6}


def test_numbers_land_in_place_and_unknown_months_stay_empty() -> None:
    filled = fill_grid(
        _template(),
        {"Checking": {date(2026, 1, 28): 123_456, date(2026, 3, 28): -505}, "Nope": {}},
    )
    cells = _cells(filled)
    assert cells["C4"] == (None, "1234.56")
    assert cells["E4"] == (None, "-5.05")
    assert cells["D4"] == ("str", "")
    assert cells["C3"] == ("str", "Jan-26")


def test_adds_a_row_at_the_end_of_its_section() -> None:
    filled = fill_grid(
        _template(),
        {"Loan": {date(2026, 2, 28): 900_000}, "Car loan": {date(2026, 2, 28): 1_500_000}},
        add_rows={"Loan": "EXPENSE ACCOUNTS"},
    )
    cells = _cells(filled)
    assert cells["A9"] == ("str", "Loan")
    assert cells["D9"] == (None, "9000.00")
    assert cells["D8"] == (None, "15000.00")
    sheet = zipfile.ZipFile(io.BytesIO(filled)).read("xl/worksheets/sheet1.xml").decode()
    assert '<dimension ref="A1:E9"' in sheet
    assert read_grid(filled).rows["loan"] == 9


def test_a_row_added_mid_sheet_moves_the_rows_below() -> None:
    filled = fill_grid(
        _template(), {"Cash": {date(2026, 1, 28): 100}}, add_rows={"Cash": "INCOME ACCOUNTS"}
    )
    grid = read_grid(filled)
    assert (grid.rows["cash"], grid.sections["expense accounts"], grid.rows["car loan"]) == (
        6,
        7,
        9,
    )
    assert _cells(filled)["C6"] == (None, "1.00")


def test_refuses_templates_it_cannot_fill_safely() -> None:
    with pytest.raises(GridError, match="formulas"):
        fill_grid(_template(formula=True), {})
    with pytest.raises(GridError, match="workbook"):
        read_grid(b"not a zip")


def test_a_broken_row_number_is_a_grid_error() -> None:
    src = zipfile.ZipFile(io.BytesIO(_template()))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as book:
        for name in src.namelist():
            data = src.read(name)
            book.writestr(name, data.replace(b'<row r="1">', b'<row r="one">'))
    with pytest.raises(GridError, match="row"):
        read_grid(out.getvalue())
