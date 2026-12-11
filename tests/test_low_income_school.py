"""School low-income fixtures. They use tiny workbooks, not PDE."""

from pathlib import Path

import pandas as pd
import pytest
from openpyxl import Workbook

from pa_edu.catalog import load_catalog
from pa_edu.check import GRAIN, _grain, _low_income_school_cell
from pa_edu.common import ROOT
from pa_edu.parse_low_income import parse_low_income, parse_low_income_school
from pa_edu.refine import COLUMNS


def _save(path: Path, sheets: dict[str, list[list]]) -> None:
    book = Workbook()
    first = True
    for name, rows in sheets.items():
        sheet = book.active if first else book.create_sheet(name)
        first = False
        sheet.title = name
        for row in rows:
            sheet.append(row)
    path.parent.mkdir(parents=True, exist_ok=True)
    book.save(path)


def _document(**extra) -> dict:
    base = {"school_year": 2008, "document_id": "li-school", "catalog_id": "low-income-2008"}
    base.update(extra)
    return base


def test_low_income_school_columns_and_text_codes(tmp_path: Path) -> None:
    path = tmp_path / "low_income.xlsx"
    _save(
        path,
        {
            "LIP by School-1": [
                ["title"],
                [],
                [],
                ["AUN", "LEA", "LEA Type", "School Number", "School", "Total Enrollment", "Low Income Enrollment", "Percent of Enrollment from Low Income Families"],
                [101260303.0, "Albert Gallatin Area SD", "SD", "0326", "Wilson", 100, 0, 0],
                [124150002, "21st Century Cyber CS", "CS", 7691, "Campus", 512, 143, 0.279297],
                [None, None, None, None, None, None, None, None],
            ],
            "0809 LI>30% Schools": [
                ["AUN", "LEA", "LEA Type", "School Number", "School", "Total Enrollment", "Low Income Enrollment", "Percent of Enrollment from Low Income Families"],
                [124150002, "21st Century Cyber CS", "CS", 7691, "Campus", 512, 143, 0.279297],
            ],
        },
    )
    frame = parse_low_income_school(path, _document())
    assert list(frame.columns) == COLUMNS["enrollment_low_income_school"]
    assert len(frame) == 2
    wilson = frame.loc[frame["school_number"] == "326"].iloc[0]
    assert wilson["aun"] == "101260303"
    assert isinstance(wilson["aun"], str)
    assert isinstance(wilson["school_number"], str)
    assert wilson["low_income_enrollment"] == 0
    assert not pd.isna(wilson["low_income_enrollment"])
    assert wilson["pct_low_income"] == 0
    assert not pd.isna(wilson["pct_low_income"])
    assert int(wilson["school_year"]) == 2008
    assert wilson["document_id"] == "li-school"
    cyber = frame.loc[frame["school_number"] == "7691"].iloc[0]
    assert cyber["pct_low_income"] == 27.9297
    assert cyber["low_income_enrollment"] == 143


def test_2005_percent_is_already_on_the_published_scale(tmp_path: Path) -> None:
    path = tmp_path / "0506 public schools percent low income.xls.xlsx"
    _save(
        path,
        {
            "0506 Public Sch % Low Income": [
                ["2005-06 Percent of Low Income by School"],
                ["AUN", "School Number", "School Name", "School Location", "Percent"],
                [101260303, "2115", "A L Wilson El Sch", "Fayette/Albert Gallatin Area SD", 40.2],
                [101260303, "0000", "Zero School", "Fayette/Albert Gallatin Area SD", 0],
                [101260303, "6001", "Blank Percent", "Fayette/Albert Gallatin Area SD", None],
                [101260303, "7607", "Half Percent", "Fayette/Albert Gallatin Area SD", 0.5],
            ],
        },
    )
    frame = parse_low_income_school(path, _document(school_year=2005, catalog_id="low-income-2005"))
    assert list(frame.columns) == COLUMNS["enrollment_low_income_school"]
    wilson = frame.loc[frame["school_number"] == "2115"].iloc[0]
    assert wilson["pct_low_income"] == 40.2
    assert wilson["lea_name"] is None or pd.isna(wilson["lea_name"])
    assert wilson["lea_type"] is None or pd.isna(wilson["lea_type"])
    assert pd.isna(wilson["total_enrollment"])
    assert pd.isna(wilson["low_income_enrollment"])
    assert wilson["school_name"] == "A L Wilson El Sch"
    zero = frame.loc[frame["school_number"] == "0"].iloc[0]
    assert zero["pct_low_income"] == 0
    assert not pd.isna(zero["pct_low_income"])
    blank = frame.loc[frame["school_number"] == "6001"].iloc[0]
    assert pd.isna(blank["pct_low_income"])
    half = frame.loc[frame["school_number"] == "7607"].iloc[0]
    assert half["pct_low_income"] == 0.5


def test_2006_short_school_codes_follow_the_school_number_rule(tmp_path: Path) -> None:
    path = tmp_path / "0607.xlsx"
    _save(
        path,
        {
            "0607 Public Sch % Low Income": [
                ["2006-07"],
                ["AUN", "LEA Name", "School Code", "School Name", "Low Income Percent"],
                [112011103.0, "Bermudian Springs SD", 3, "Bermudian Springs HS", 18],
                [112013753, "Gettysburg Area SD", "0006", "Franklin Twp El Sch", 0.5],
                [113361703, "Conestoga Valley SD", 2523, "Penn Johns El Sch", 0],
            ],
        },
    )
    parsed = parse_low_income(path, _document(school_year=2006, catalog_id="low-income-2006"))
    assert set(parsed) == {"enrollment_low_income_school"}
    frame = parsed["enrollment_low_income_school"]
    assert set(frame["school_number"]) == {"3", "6", "2523"}
    short = frame.loc[frame["school_number"] == "3"].iloc[0]
    assert short["aun"] == "112011103"
    assert short["pct_low_income"] == 18
    assert short["lea_type"] is None or pd.isna(short["lea_type"])
    assert pd.isna(short["total_enrollment"])
    half = frame.loc[frame["school_number"] == "6"].iloc[0]
    assert half["pct_low_income"] == 0.5
    zero = frame.loc[frame["school_number"] == "2523"].iloc[0]
    assert zero["pct_low_income"] == 0
    assert not pd.isna(zero["pct_low_income"])


def test_2007_not_submitted_is_null_and_a_published_percent_stays(tmp_path: Path) -> None:
    path = tmp_path / "0708.xlsx"
    _save(
        path,
        {
            "0708 Public Sch % Low Income": [
                ["2007-08"],
                ["AUN", "LEA", "LEA Type", "School Number", "School", "Percent of Enrollment From Low-Income Families"],
                [124150002, "21st Century Cyber CS", "CS", "7691", "21st Century Cyber CS", 22.287968],
                [119350303, "Abington Heights SD", "SD", "6398", "South Abington Sch", "Not Submitted by LEA"],
            ],
        },
    )
    frame = parse_low_income(path, _document(school_year=2007))["enrollment_low_income_school"]
    cyber = frame.loc[frame["aun"] == "124150002"].iloc[0]
    assert cyber["pct_low_income"] == 22.287968
    assert cyber["lea_name"] == "21st Century Cyber CS"
    missing = frame.loc[frame["school_number"] == "6398"].iloc[0]
    assert pd.isna(missing["pct_low_income"])


def test_starred_count_is_null_and_unknown_text_raises(tmp_path: Path) -> None:
    path = tmp_path / "star.xlsx"
    header = ["SUBMITTING AUN", "LEA NAME", "LEA TYPE", "SCHOOL NUMBER", "SCHOOL NAME", "TOTAL ENROLLMENT", "LOW-INCOME ENROLLMENT", "PERCENT OF ENROLLMENT FROM LOW INCOME FAMILIES"]
    _save(
        path,
        {
            "2022 LIP by School": [
                ["title"],
                [],
                [],
                header,
                [116471111, "Danville Ctr Adolescent Female", "SJCI", "7627", "Danville", 26, "26*", 1],
            ],
        },
    )
    frame = parse_low_income_school(path, _document(school_year=2021, catalog_id="low-income-2021"))
    row = frame.iloc[0]
    assert row["total_enrollment"] == 26
    assert pd.isna(row["low_income_enrollment"])
    assert row["pct_low_income"] == 100
    junk = tmp_path / "junk.xlsx"
    _save(
        junk,
        {
            "2022 LIP by School": [
                ["title"],
                [],
                [],
                header,
                [116471111, "Danville", "SJCI", "7627", "Danville", 26, "see note", 1],
            ],
        },
    )
    with pytest.raises(ValueError, match="non-numeric text 'see note'"):
        parse_low_income_school(junk, _document(school_year=2021))


def test_2025_unnamed_column_is_ignored_only_for_that_catalog_id(tmp_path: Path) -> None:
    path = tmp_path / "2526.xlsx"
    rows = [
        ["title"],
        [],
        [],
        ["SUBMITTING AUN", "LEA NAME", "LEA TYPE", "SCHOOL NUMBER", "SCHOOL NAME", "TOTAL ENROLLMENT", "LOW-INCOME ENROLLMENT", "PERCENT OF ENROLLMENT FROM LOW INCOME FAMILIES", None],
        [124150002, "21st Century Cyber CS", "Cyber CS", "7691", "21st Century Cyber CS", 873, 106, 0.1214, 0.0011],
    ]
    _save(path, {"2026 LIP by School": rows, "2026 LIP by School > 30%": rows})
    frame = parse_low_income_school(path, _document(school_year=2025, catalog_id="low-income-2025"))
    row = frame.iloc[0]
    assert len(frame) == 1
    assert row["pct_low_income"] == 12.14
    assert row["low_income_enrollment"] == 106
    assert 0.0011 not in set(row.dropna())
    with pytest.raises(ValueError, match="unknown header at position 9"):
        parse_low_income_school(path, _document(school_year=2025, catalog_id="low-income-2024"))


def test_missing_sheet_two_sheets_and_unknown_header_raise(tmp_path: Path) -> None:
    missing = tmp_path / "lea-only.xlsx"
    _save(missing, {"LIP by LEA": [["AUN"], [101260303]]})
    with pytest.raises(ValueError, match="lea-only.xlsx has no school low-income sheet"):
        parse_low_income_school(missing, _document())

    both = tmp_path / "two.xlsx"
    header = ["AUN", "School Number", "School", "Percent"]
    _save(
        both,
        {
            "LIP by School": [header, [101260303, "1", "One", 10]],
            "LIP by School-1": [header, [101260303, "2", "Two", 20]],
        },
    )
    with pytest.raises(ValueError, match="two.xlsx has more than one school low-income sheet"):
        parse_low_income_school(both, _document(school_year=2006))

    extra = tmp_path / "extra.xlsx"
    _save(
        extra,
        {
            "LIP by School": [
                ["AUN", "School Number", "School", "Percent", "Notes"],
                [101260303, "1", "One", 10, "no"],
            ],
        },
    )
    with pytest.raises(ValueError, match="extra.xlsx sheet LIP by School has unknown header 'notes'"):
        parse_low_income_school(extra, _document(school_year=2006))


def test_repeated_school_key_raises(tmp_path: Path) -> None:
    path = tmp_path / "dups.xlsx"
    _save(
        path,
        {
            "0506 Public Sch % Low Income": [
                ["AUN", "School Number", "School Name", "School Location", "Percent"],
                [105258303, "6145", "North East HS", "Erie/North East SD", 0],
                [105258303, "6145", "North East HS", "Erie/North East SD", 28.2],
            ],
        },
    )
    with pytest.raises(ValueError, match="repeats AUN 105258303 school 6145"):
        parse_low_income_school(path, _document(school_year=2005, catalog_id="low-income-2005"))


def test_row_count_drops_rows_with_no_aun(tmp_path: Path) -> None:
    path = tmp_path / "rows.xlsx"
    _save(
        path,
        {
            "LIP by School": [
                ["title"],
                [],
                [],
                ["AUN", "LEA", "LEA Type", "School Number", "School", "Total Enrollment", "Low Income Enrollment", "Percent of Enrollment from Low Income Families"],
                [101260303, "Albert Gallatin Area SD", "SD", "2115", "Wilson", 10, 4, 0.4],
                [None, "No AUN", "SD", "1", "Skip", 10, 4, 0.4],
                ["May 15, 2012 10:46:00 AM", None, None, "- 1 -", None, None, "www.pimsreports.state.pa.us", None],
                [124150002, "21st Century Cyber CS", "CS", "7691", "Campus", 10, 1, 0.1],
            ],
        },
    )
    frame = parse_low_income_school(path, _document())
    assert len(frame) == 2
    assert set(frame["aun"]) == {"101260303", "124150002"}


def test_school_rows_are_not_added_to_the_lea_rows(tmp_path: Path) -> None:
    path = tmp_path / "both.xlsx"
    header = ["AUN", "LEA", "LEA Type", "School Number", "School", "Total Enrollment", "Low Income Enrollment", "Percent of Enrollment from Low Income Families"]
    _save(
        path,
        {
            "LIP by LEA-2": [
                ["title"],
                [],
                [],
                ["AUN", "LEA", "LEA Type", "Total Enrollment", "Low Income Enrollment", "Percent of Enrollment from Low Income Families"],
                [124150002, "21st Century Cyber CS", "CS", 996, 71, 0.0712],
            ],
            "LIP by School-1": [
                ["title"],
                [],
                [],
                header,
                [124150002, "21st Century Cyber CS", "CS", "7691", "Campus", 512, 10, 0.02],
            ],
        },
    )
    parsed = parse_low_income(path, _document())
    lea = parsed["enrollment_low_income"].iloc[0]
    school = parsed["enrollment_low_income_school"].iloc[0]
    assert lea["low_income_enrollment"] == 71
    assert school["low_income_enrollment"] == 10


def test_low_income_school_rows_are_not_duplicated_across_two_catalog_entries() -> None:
    entries = [
        entry
        for entry in load_catalog(ROOT / "sources" / "catalog.toml")
        if entry.parser == "low_income" and entry.status == "stable"
    ]
    years = [entry.school_year for entry in entries]
    assert years == list(range(2006, 2026))
    assert len(years) == len(set(years))
    left = next(entry for entry in load_catalog(ROOT / "sources" / "catalog.toml") if entry.id == "low-income-2005")
    assert left.status == "review"


def test_duplicate_school_key_fails_the_grain_check() -> None:
    keys = GRAIN["enrollment_low_income_school"]
    assert keys == ["aun", "school_number", "school_year"]
    row = {key: "1" for key in keys}
    row["school_year"] = 2024
    frame = pd.DataFrame([row, row])
    tables = {name: pd.DataFrame(columns=columns) for name, columns in GRAIN.items()}
    tables["enrollment_low_income_school"] = frame
    errors = _grain(tables)
    assert any("enrollment_low_income_school" in error for error in errors)


def test_check_reads_the_workbook_cell(tmp_path: Path) -> None:
    path = tmp_path / "check.xlsx"
    _save(
        path,
        {
            "LIP by School-1": [
                ["title"],
                [],
                [],
                ["AUN", "LEA", "LEA Type", "School Number", "School", "Total Enrollment", "Low Income Enrollment", "Percent of Enrollment from Low Income Families"],
                [124150002, "21st Century Cyber CS", "CS", "7691", "Campus", 512, 0, 0.279297],
                [119350303, "Abington Heights SD", "SD", "6398", "South", 10, None, "Not Submitted by LEA"],
            ],
        },
    )
    document = _document()
    frame = parse_low_income_school(path, document)
    index = {
        "current": {"low-income-2008": "doc"},
        "documents": {
            "doc": {
                "parser": "low_income",
                "status": "stable",
                "school_year": 2008,
                "catalog_id": "low-income-2008",
                "path": str(path),
            }
        },
    }
    tables = {"enrollment_low_income_school": frame}
    assert _low_income_school_cell(tables, index, {"school_year": 2008, "aun": "124150002", "school_number": "7691"}) == []
    assert _low_income_school_cell(tables, index, {"school_year": 2008, "aun": "119350303", "school_number": "6398"}) == []
    broken = frame.copy()
    broken.loc[broken["school_number"] == "7691", "low_income_enrollment"] = 5
    tables = {"enrollment_low_income_school": broken}
    errors = _low_income_school_cell(tables, index, {"school_year": 2008, "aun": "124150002", "school_number": "7691"})
    assert errors
    assert "0" in errors[0]
