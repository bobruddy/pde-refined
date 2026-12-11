"""AFR reference workbooks: function totals and object totals, kept apart from the ledger."""

from pathlib import Path

import pandas as pd
import pytest
from openpyxl import Workbook

from pa_edu.catalog import load_catalog, load_checks
from pa_edu.check import (
    GRAIN,
    _afr_function_total_cell,
    _afr_object_total_cell,
    _afr_reference_reconciliation,
    _grain,
)
from pa_edu.common import ROOT
from pa_edu.parse_afr_reference import parse_afr_reference
from pa_edu.refine import COLUMNS


def _save(path: Path, sheets: dict[str, list]) -> None:
    book = Workbook()
    names = list(sheets)
    book.active.title = names[0]
    for name in names[1:]:
        book.create_sheet(name)
    for name, rows in sheets.items():
        for row in rows:
            book[name].append(row)
    book.save(path)


def _year_label(year: int) -> str:
    return f"{year}-{(year + 1) % 100:02d}"


def _function_header(year: int) -> list:
    if year == 2015:
        first, name = None, "School District"
    elif year in (2017, 2018):
        first, name = "Ctgy", "School District"
    elif year >= 2023:
        first, name = "Ctg", "LEA Name"
    else:
        first, name = "Cat", "School District"
    return [
        first,
        "AUN",
        name,
        "County",
        "Total Expenditures ",
        "Instruction\n1000",
        "Regular Programs 1100",
        "Regular Programs 1110",
        "Other 1190",
    ]


def _function_rows() -> list[list]:
    return [
        [None, 101260303.0, "Albert Gallatin Area SD", "Fayette", 100, 100, 40, None, 0],
        [None, 112011103, "Bermudian Springs SD", "Adams", 10, 10, 10, 7, 3],
        ["School District", None, "School District", None, 999, 999, 999, 999, 999],
    ]


def _function_sheets(drop_year: int | None = None, extra_header: str | None = None, extra_sheet: str | None = None) -> dict:
    sheets = {}
    for year in range(2015, 2025):
        if year == drop_year:
            continue
        header = _function_header(year)
        rows = [_function_rows()[index][:] for index in range(3)]
        if extra_header and year == 2024:
            header = header + [extra_header]
            for row in rows:
                row.append(1)
        sheets[_year_label(year)] = [header, *rows]
    if extra_sheet:
        sheets[extra_sheet] = [["AUN"], [1]]
    return sheets


def _object_header(year: int) -> list:
    first = "Ctgy" if year in (2017, 2018) else "Cat"
    return [
        first,
        "AUN",
        "LEA Name",
        "County",
        "Object 100\nPersonnel Services - Salaries",
        "Object 200\nPersonnel Services - Employee Benefits",
        "Object 220 Social Security Contributions",
        "Object 230 Retirement Contributions",
        "Total",
    ]


def _object_rows() -> list[list]:
    return [
        [None, 101260303.0, "Albert Gallatin Area SD", "Fayette", 5, 9, 1, 4, 14],
        [None, 112011103, "Bermudian Springs SD", "Adams", 1, 2, None, 0, 3],
        ["Total", None, "Total", None, 999, 999, 999, 999, 999],
    ]


def _object_sheets() -> dict:
    sheets = {}
    for year in range(2014, 2025):
        sheets[_year_label(year)] = [_object_header(year), *_object_rows()]
    return sheets


def _document(catalog_id: str) -> dict:
    return {"catalog_id": catalog_id, "document_id": "doc-ref", "school_year": None}


def test_function_workbook_keeps_published_cells_and_marks_parents(tmp_path: Path) -> None:
    path = tmp_path / "finances afr expdetail.xlsx"
    _save(path, _function_sheets())
    frame = parse_afr_reference(path, _document("afr-expdetail"))["afr_function_total"]
    assert list(frame.columns) == COLUMNS["afr_function_total"]
    assert "fund_code" not in frame.columns
    assert set(frame["school_year"]) == set(range(2015, 2025))
    assert set(frame["document_id"]) == {"doc-ref"}
    assert 999 not in set(frame["amount"])

    albert = frame.loc[(frame["school_year"] == 2024) & (frame["aun"] == "101260303")]
    assert albert["aun"].iloc[0] == "101260303"
    assert not pd.api.types.is_numeric_dtype(frame["aun"])
    assert not pd.api.types.is_numeric_dtype(frame["function_code"])
    assert set(albert["function_code"]) == {"1000", "1100", "1190"}
    assert float(albert.loc[albert["function_code"] == "1000", "amount"].iloc[0]) == 100
    assert pd.isna(albert.loc[albert["function_code"] == "1000", "parent_code"].iloc[0])
    assert float(albert.loc[albert["function_code"] == "1190", "amount"].iloc[0]) == 0
    assert albert.loc[albert["function_code"] == "1100", "parent_code"].iloc[0] == "1000"

    springs = frame.loc[(frame["school_year"] == 2024) & (frame["aun"] == "112011103")]
    child = springs.loc[springs["function_code"] == "1110"].iloc[0]
    assert child["parent_code"] == "1100"
    assert float(child["amount"]) == 7
    assert pd.isna(springs.loc[springs["function_code"] == "1000", "parent_code"].iloc[0])

    for year in (2015, 2017):
        older = frame.loc[
            (frame["school_year"] == year)
            & (frame["aun"] == "101260303")
            & (frame["function_code"] == "1000")
        ]
        assert float(older.iloc[0]["amount"]) == 100


def test_object_workbook_keeps_200_beside_220_and_230(tmp_path: Path) -> None:
    path = tmp_path / "finances afr majorobject.xlsx"
    _save(path, _object_sheets())
    frame = parse_afr_reference(path, _document("afr-majorobject"))["afr_object_total"]
    assert list(frame.columns) == COLUMNS["afr_object_total"]
    assert set(frame["school_year"]) == set(range(2014, 2025))
    albert = frame.loc[(frame["school_year"] == 2024) & (frame["aun"] == "101260303")]
    assert set(albert["object_code"]) == {"100", "200", "220", "230"}
    assert float(albert.loc[albert["object_code"] == "200", "amount"].iloc[0]) == 9
    assert pd.isna(albert.loc[albert["object_code"] == "200", "parent_code"].iloc[0])
    assert albert.loc[albert["object_code"] == "220", "parent_code"].iloc[0] == "200"
    assert albert.loc[albert["object_code"] == "230", "parent_code"].iloc[0] == "200"
    springs = frame.loc[(frame["school_year"] == 2024) & (frame["aun"] == "112011103")]
    assert "220" not in set(springs["object_code"])
    assert float(springs.loc[springs["object_code"] == "230", "amount"].iloc[0]) == 0
    ctgy = frame.loc[
        (frame["school_year"] == 2017)
        & (frame["aun"] == "101260303")
        & (frame["object_code"] == "220")
    ]
    assert float(ctgy.iloc[0]["amount"]) == 1
    assert ctgy.iloc[0]["parent_code"] == "200"


def test_unknown_header_raises(tmp_path: Path) -> None:
    path = tmp_path / "finances afr expdetail.xlsx"
    _save(path, _function_sheets(extra_header="Not A Code"))
    with pytest.raises(ValueError, match=r"finances afr expdetail.xlsx sheet 2024-25 has unknown header 'Not A Code'"):
        parse_afr_reference(path, _document("afr-expdetail"))


def test_bad_sheet_name_raises(tmp_path: Path) -> None:
    path = tmp_path / "finances afr expdetail.xlsx"
    _save(path, _function_sheets(extra_sheet="Notes"))
    with pytest.raises(ValueError, match=r"finances afr expdetail.xlsx has unexpected sheet Notes"):
        parse_afr_reference(path, _document("afr-expdetail"))


def test_a_year_that_is_not_plus_one_raises(tmp_path: Path) -> None:
    path = tmp_path / "finances afr expdetail.xlsx"
    _save(path, _function_sheets(extra_sheet="2024-26"))
    with pytest.raises(ValueError, match=r"has unexpected sheet 2024-26"):
        parse_afr_reference(path, _document("afr-expdetail"))


def test_missing_year_raises(tmp_path: Path) -> None:
    path = tmp_path / "finances afr expdetail.xlsx"
    _save(path, _function_sheets(drop_year=2016))
    with pytest.raises(ValueError, match=r"finances afr expdetail.xlsx is missing sheet 2016-17"):
        parse_afr_reference(path, _document("afr-expdetail"))


def test_duplicate_reference_key_fails_the_grain_check() -> None:
    for table, code in (("afr_function_total", "function_code"), ("afr_object_total", "object_code")):
        assert GRAIN[table] == ["aun", "school_year", code]
        row = {"aun": "101260303", "school_year": 2024, code: "1000"}
        frame = pd.DataFrame([row, row])
        tables = {name: pd.DataFrame(columns=columns) for name, columns in GRAIN.items()}
        tables[table] = frame
        errors = _grain(tables)
        assert any(table in error for error in errors)


def test_check_reads_the_workbook_cell(tmp_path: Path) -> None:
    function_path = tmp_path / "finances afr expdetail.xlsx"
    _save(function_path, _function_sheets())
    function = parse_afr_reference(function_path, _document("afr-expdetail"))["afr_function_total"]
    function_index = {
        "current": {"afr-expdetail": "doc-ref"},
        "documents": {"doc-ref": {"catalog_id": "afr-expdetail", "path": str(function_path)}},
    }
    cell = {"school_year": 2024, "aun": "112011103", "function_code": "1110"}
    assert _afr_function_total_cell({"afr_function_total": function}, function_index, cell) == []
    blank = {"school_year": 2024, "aun": "101260303", "function_code": "1110"}
    assert _afr_function_total_cell({"afr_function_total": function}, function_index, blank) == []
    broken = function.copy()
    broken.loc[(broken["aun"] == "112011103") & (broken["function_code"] == "1110"), "amount"] = 5
    errors = _afr_function_total_cell({"afr_function_total": broken}, function_index, cell)
    assert errors and "5.0" in errors[0] and "7.0" in errors[0]

    object_path = tmp_path / "finances afr majorobject.xlsx"
    _save(object_path, _object_sheets())
    objects = parse_afr_reference(object_path, _document("afr-majorobject"))["afr_object_total"]
    object_index = {
        "current": {"afr-majorobject": "doc-ref"},
        "documents": {"doc-ref": {"catalog_id": "afr-majorobject", "path": str(object_path)}},
    }
    object_cell = {"school_year": 2024, "aun": "101260303", "object_code": "220"}
    assert _afr_object_total_cell({"afr_object_total": objects}, object_index, object_cell) == []


def test_reconciliation_uses_exact_functions_and_major_objects() -> None:
    functions = pd.DataFrame([
        {
            "aun": "101260303",
            "school_year": 2024,
            "function_code": "1110",
            "parent_code": "1100",
            "amount": 7.0,
            "document_id": "doc",
        }
    ])
    objects = pd.DataFrame([
        {
            "aun": "101260303",
            "school_year": 2024,
            "object_code": "100",
            "parent_code": pd.NA,
            "amount": 7.0,
            "document_id": "doc",
        },
        {
            "aun": "101260303",
            "school_year": 2024,
            "object_code": "220",
            "parent_code": "200",
            "amount": 2.0,
            "document_id": "doc",
        },
    ])
    expense = pd.DataFrame([
        {"aun": "101260303", "school_year": 2024, "fund_code": "10", "function_code": "1110", "object_code": "100", "total_amount": 4.0},
        {"aun": "101260303", "school_year": 2024, "fund_code": "10", "function_code": "1110", "object_code": "110", "total_amount": 3.0},
        {"aun": "101260303", "school_year": 2024, "fund_code": "10", "function_code": "1190", "object_code": "220", "total_amount": 2.0},
        {"aun": "101260303", "school_year": 2024, "fund_code": "20", "function_code": "1110", "object_code": "100", "total_amount": 100.0},
    ])
    tables = {
        "afr_function_total": functions,
        "afr_object_total": objects,
        "afr_expenditure": expense,
    }
    assert _afr_reference_reconciliation(tables) == []
    objects.loc[objects["object_code"] == "100", "amount"] = 8
    errors = _afr_reference_reconciliation(tables)
    assert len(errors) == 1
    assert "afr_object_total" in errors[0]
    assert "101260303" in errors[0]


def test_catalog_and_checks_cover_the_reference_workbooks() -> None:
    entries = {entry.id: entry for entry in load_catalog(ROOT / "sources" / "catalog.toml")}
    for catalog_id in ("afr-expdetail", "afr-majorobject"):
        assert entries[catalog_id].status == "stable"
        assert entries[catalog_id].parser == "afr_reference"
        assert entries[catalog_id].school_year is None
    text = (ROOT / "sources" / "catalog.toml").read_text()
    assert "Stays in review (issue #11)" not in text
    assert "The Total Expenditures column is not stored." in text
    assert "The Total column is not stored." in text
    checks = load_checks(ROOT / "sources" / "checks.toml")
    assert {cell["school_year"] for cell in checks["afr_function_total_cell"]} >= {2015, 2021, 2024}
    assert {cell["school_year"] for cell in checks["afr_object_total_cell"]} >= {2015, 2021, 2024}
