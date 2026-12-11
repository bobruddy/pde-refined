"""District PSSA and Keystone proficiency results, and the school-level workbooks.

PDE publishes one workbook per spring assessment year. Catalog `school_year` is
the start year of that school year (2024 → spring 2025 file). Rows with fewer
than 11 students are suppressed in the source; those percents stay null.

School PSSA and school Keystone are different workbooks and a different grain
from the district files. Both land in `assessment_result_school`.
`pct_proficient_and_above` stays null in this table when that column is absent.
The school view fills that cell from advanced plus proficient. `growth` is
the 2015 PSSA PVAAS column, not a proficiency, and it is not added into the
LEA view. The 2014 Keystone school file has no AUN. Its header row starts
with `Schl`, the subject is the published letter, and suppression is the
text `IS`. `refine` fills `aun` from the unique `school_number` on `school`.
The 2020 school files publish two comparison columns, which are not stored.
"""

from __future__ import annotations

import re
from pathlib import Path

import pandas as pd

from pa_edu.codes import as_amount, as_code, as_text, read_grid, read_headed, sheet_names

SUBJECT = {
    "english language arts": "ela",
    "math": "math",
    "mathematics": "math",
    "science": "science",
    "algebra i": "algebra_i",
    "algebra 1": "algebra_i",
    "biology": "biology",
    "literature": "literature",
}
COLUMN = {
    "year": "year",
    "aun": "aun",
    "county": "county",
    "district name": "lea_name",
    "district": "lea_name",
    "subject": "subject",
    "group": "student_group",
    "grade": "grade",
    "number scored": "number_scored",
    "percent advanced": "pct_advanced",
    "percent proficient": "pct_proficient",
    "percent basic": "pct_basic",
    "percent below basic": "pct_below_basic",
    "percent proficient and above": "pct_proficient_and_above",
    "percent advanced/proficient": "pct_proficient_and_above",
    "% advanced/proficient": "pct_proficient_and_above",
    "% proficient and above": "pct_proficient_and_above",
}


SCHOOL_COLUMN = {
    "year": "year",
    "aun": "aun",
    "school number": "school_number",
    "county": "county",
    "district name": "lea_name",
    "district": "lea_name",
    "school name": "school_name",
    "school": "school_name",
    "subject": "subject",
    "group": "student_group",
    "grade": "grade",
    "number scored": "number_scored",
    "% advanced": "pct_advanced",
    "percent advanced": "pct_advanced",
    "% proficient": "pct_proficient",
    "percent proficient": "pct_proficient",
    "% basic": "pct_basic",
    "percent basic": "pct_basic",
    "% below basic": "pct_below_basic",
    "percent below basic": "pct_below_basic",
    "percent proficient and above": "pct_proficient_and_above",
    "% advanced/proficient": "pct_proficient_and_above",
    "% proficient and above": "pct_proficient_and_above",
    "percent advanced/proficient": "pct_proficient_and_above",
    "growth**": "growth",
}
# Published on the 2020 school files only. Issue #26: not stored.
SCHOOL_IGNORED_2020 = (
    "Difference in Number Scored From 2019",
    "Percent Reduction From 2019",
)
SCHOOL_REQUIRED = {
    "aun",
    "school_number",
    "lea_name",
    "school_name",
    "subject",
    "student_group",
    "grade",
    "number_scored",
    "pct_advanced",
    "pct_proficient",
    "pct_basic",
    "pct_below_basic",
}
SCHOOL_OUTPUT = [
    "aun",
    "school_number",
    "school_name",
    "school_year",
    "assessment",
    "subject",
    "grade",
    "student_group",
    "number_scored",
    "pct_advanced",
    "pct_proficient",
    "pct_basic",
    "pct_below_basic",
    "pct_proficient_and_above",
    "growth",
    "lea_name",
    "county",
    "document_id",
]
_UNNAMED = re.compile(r"unnamed: \d+(?:\.\d+)?")


def parse_pssa(path: Path, document: dict) -> dict[str, pd.DataFrame]:
    return {"assessment_result": _parse(path, document, "pssa")}


def parse_keystone(path: Path, document: dict) -> dict[str, pd.DataFrame]:
    return {"assessment_result": _parse(path, document, "keystone")}


def parse_pssa_school(path: Path, document: dict) -> dict[str, pd.DataFrame]:
    return {"assessment_result_school": _parse_school(path, document, "pssa")}


def parse_keystone_school(path: Path, document: dict) -> dict[str, pd.DataFrame]:
    return {"assessment_result_school": _parse_school(path, document, "keystone")}


def _parse(path: Path, document: dict, assessment: str) -> pd.DataFrame:
    school_year = int(document["school_year"])
    document_id = document["document_id"]
    frame = read_headed(path, _sheet(path, assessment), 0)
    frame = _rename(frame)
    required = {"aun", "subject", "student_group", "grade", "pct_proficient_and_above"}
    missing = required - set(frame.columns)
    if missing:
        raise ValueError(f"{path.name} missing columns {sorted(missing)}")
    frame = frame.loc[frame["aun"].map(as_text).notna()].copy()
    frame["aun"] = as_code(frame["aun"], 9)
    frame["school_year"] = school_year
    frame["assessment"] = assessment
    frame["document_id"] = document_id
    frame["subject"] = frame["subject"].map(_subject)
    frame["grade"] = frame["grade"].map(_grade)
    frame["student_group"] = frame["student_group"].map(lambda value: as_text(value) or "")
    frame["lea_name"] = frame.get("lea_name", pd.Series(index=frame.index)).map(as_text)
    frame["county"] = frame.get("county", pd.Series(index=frame.index)).map(_county)
    for column in (
        "number_scored",
        "pct_advanced",
        "pct_proficient",
        "pct_basic",
        "pct_below_basic",
        "pct_proficient_and_above",
    ):
        if column in frame.columns:
            frame[column] = as_amount(frame[column])
        else:
            frame[column] = pd.NA
    if "year" in frame.columns:
        published = pd.to_numeric(frame["year"], errors="coerce")
        unexpected = published.dropna().loc[published != school_year + 1]
        if len(unexpected):
            raise ValueError(
                f"{path.name} Year values {sorted(unexpected.unique())} "
                f"do not match school_year {school_year} (expected {school_year + 1})"
            )
    frame = frame.loc[frame["subject"].notna() & frame["grade"].notna()].copy()
    return frame.loc[
        :,
        [
            "aun",
            "school_year",
            "assessment",
            "subject",
            "grade",
            "student_group",
            "number_scored",
            "pct_advanced",
            "pct_proficient",
            "pct_basic",
            "pct_below_basic",
            "pct_proficient_and_above",
            "lea_name",
            "county",
            "document_id",
        ],
    ]


def _sheet(path: Path, assessment: str) -> str:
    names = sheet_names(path)
    preferred = "pssa" if assessment == "pssa" else "keystone"
    for name in names:
        if name.casefold() == preferred:
            return name
    for name in names:
        frame = read_headed(path, name, 0)
        labels = {re.sub(r"\s+", " ", str(column).replace("\n", " ")).strip().casefold() for column in frame.columns}
        if "aun" in labels and "year" in labels and "subject" in labels:
            return name
    return names[0]


def _rename(frame: pd.DataFrame) -> pd.DataFrame:
    mapping = {}
    for column in frame.columns:
        key = re.sub(r"\s+", " ", str(column).replace("\n", " ")).strip().casefold()
        if key in COLUMN:
            mapping[column] = COLUMN[key]
    return frame.rename(columns=mapping)


def _subject(value: object) -> object:
    text = as_text(value)
    if text is None:
        return pd.NA
    return SUBJECT.get(text.casefold(), text.casefold().replace(" ", "_"))


def _grade(value: object) -> object:
    text = as_text(value)
    if text is None:
        return pd.NA
    folded = text.casefold()
    if folded in {"total", "district total", "school total"}:
        return "total"
    if text.isdigit():
        return f"{int(text):03d}"
    return folded


# 2014 Keystone school workbook. There is no AUN column. `Schl` is the school
# number. Subject is the published letter. `IS`, `NA`, and `NULL` are suppression.
SCHL_COLUMN = {
    "schl": "school_number",
    "district name": "lea_name",
    "school name": "school_name",
    "subject": "subject",
    "grade": "grade",
    "student_group_name": "student_group",
    "n scored": "number_scored",
    "pct. advanced": "pct_advanced",
    "pct. proficient": "pct_proficient",
    "pct. basic": "pct_basic",
    "pct. below basic": "pct_below_basic",
    "growth": "growth",
}
_EXTRACT_META = {"document_id", "sheet", "source_row"}


def _parse_school(path: Path, document: dict, assessment: str) -> pd.DataFrame:
    try:
        sheet = _school_sheet(path)
    except ValueError:
        if assessment != "keystone":
            raise
        found = read_keystone_2014_school(path)
        if found is None:
            raise
        return _parse_keystone_2014(path, document, found[1])
    school_year = int(document["school_year"])
    document_id = document["document_id"]
    frame = read_headed(path, sheet, 0)
    frame = _drop_blank_headers(path, frame)
    frame = _rename_school(path, frame, school_year)
    missing = SCHOOL_REQUIRED - set(frame.columns)
    if missing:
        raise ValueError(f"{path.name} missing columns {sorted(missing)}")
    frame = frame.loc[frame["aun"].map(as_text).notna()].copy()
    frame["aun"] = as_code(frame["aun"], 9)
    frame["school_number"] = _school_number(frame["school_number"])
    frame["school_year"] = school_year
    frame["assessment"] = assessment
    frame["document_id"] = document_id
    frame["subject"] = frame["subject"].map(_subject)
    frame["grade"] = frame["grade"].map(_grade)
    frame["student_group"] = frame["student_group"].map(lambda value: as_text(value) or "")
    frame["lea_name"] = frame["lea_name"].map(as_text)
    frame["school_name"] = frame["school_name"].map(as_text)
    if "county" in frame.columns:
        frame["county"] = frame["county"].map(_county)
    else:
        frame["county"] = pd.Series(pd.NA, index=frame.index, dtype="object")
    for column in (
        "number_scored",
        "pct_advanced",
        "pct_proficient",
        "pct_basic",
        "pct_below_basic",
        "pct_proficient_and_above",
        "growth",
    ):
        if column in frame.columns:
            frame[column] = as_amount(frame[column])
        else:
            frame[column] = as_amount(pd.Series(pd.NA, index=frame.index))
    if "year" in frame.columns:
        published = pd.to_numeric(frame["year"], errors="coerce")
        unexpected = published.dropna().loc[published != school_year + 1]
        if len(unexpected):
            raise ValueError(
                f"{path.name} Year values {sorted(unexpected.unique())} "
                f"do not match school_year {school_year} (expected {school_year + 1})"
            )
    incomplete = (
        frame["aun"].isna()
        | frame["school_number"].isna()
        | frame["school_name"].isna()
        | frame["lea_name"].isna()
        | frame["subject"].isna()
        | frame["grade"].isna()
        | frame["student_group"].eq("")
    )
    if incomplete.any():
        raise ValueError(
            f"{path.name} has {int(incomplete.sum())} school rows missing an identity field"
        )
    return frame.loc[:, SCHOOL_OUTPUT]


def read_keystone_2014_school(path: Path) -> tuple[str, pd.DataFrame] | None:
    """Headed 2014 Keystone school sheet, or None when this file is a later layout.

    The published header is not row 1, and the extract keeps the title as the
    column names because that row has no AUN. The header is the row whose
    first identifier is ``Schl``.
    """
    found: list[tuple[str, pd.DataFrame]] = []
    for name in sheet_names(path):
        grid = _grid_without_meta(path, name)
        for index in range(min(40, len(grid))):
            keys = [_header_key(value) for value in grid.iloc[index].tolist()]
            if "schl" not in keys:
                continue
            positions = [
                column
                for column, value in enumerate(grid.iloc[index].tolist())
                if as_text(value) is not None
            ]
            labels = [str(as_text(grid.iat[index, column])) for column in positions]
            body = grid.iloc[index + 1 :, positions].copy()
            body.columns = labels
            body = body.dropna(how="all")
            found.append((name, body.reset_index(drop=True)))
            break
    if not found:
        return None
    if len(found) != 1:
        names = [name for name, _frame in found]
        raise ValueError(f"{path.name} has school sheets {names}")
    return found[0]


def _parse_keystone_2014(path: Path, document: dict, frame: pd.DataFrame) -> pd.DataFrame:
    school_year = int(document["school_year"])
    document_id = document["document_id"]
    labels = [str(column) for column in frame.columns]
    keys = [_header_key(column) for column in labels]
    unknown = [label for label, key in zip(labels, keys, strict=True) if key not in SCHL_COLUMN]
    if unknown:
        raise ValueError(f"{path.name} has unknown columns {unknown}")
    missing = sorted(set(SCHL_COLUMN) - set(keys))
    if missing:
        raise ValueError(f"{path.name} missing columns {missing}")
    if len(keys) != len(set(keys)):
        raise ValueError(f"{path.name} repeats columns {labels}")
    renamed = frame.rename(columns={label: SCHL_COLUMN[key] for label, key in zip(labels, keys, strict=True)})
    renamed = renamed.loc[renamed["school_number"].map(as_text).notna()].copy()
    renamed["aun"] = pd.Series(pd.NA, index=renamed.index, dtype="string")
    renamed["school_number"] = _school_number(renamed["school_number"])
    renamed["school_year"] = school_year
    renamed["assessment"] = "keystone"
    renamed["document_id"] = document_id
    renamed["subject"] = renamed["subject"].map(_subject)
    renamed["grade"] = renamed["grade"].map(_grade)
    renamed["student_group"] = renamed["student_group"].map(lambda value: as_text(value) or "")
    renamed["lea_name"] = renamed["lea_name"].map(as_text)
    renamed["school_name"] = renamed["school_name"].map(as_text)
    renamed["county"] = pd.Series(pd.NA, index=renamed.index, dtype="object")
    for column in (
        "number_scored",
        "pct_advanced",
        "pct_proficient",
        "pct_basic",
        "pct_below_basic",
        "pct_proficient_and_above",
        "growth",
    ):
        if column in renamed.columns:
            renamed[column] = as_amount(renamed[column])
        else:
            renamed[column] = as_amount(pd.Series(pd.NA, index=renamed.index))
    incomplete = (
        renamed["school_number"].isna()
        | renamed["school_name"].isna()
        | renamed["lea_name"].isna()
        | renamed["subject"].isna()
        | renamed["grade"].isna()
        | renamed["student_group"].eq("")
    )
    if incomplete.any():
        raise ValueError(f"{path.name} has {int(incomplete.sum())} school rows missing an identity field")
    return renamed.loc[:, SCHOOL_OUTPUT]


def _grid_without_meta(path: Path, sheet: str) -> pd.DataFrame:
    grid = read_grid(path, sheet)
    if grid.empty:
        return grid
    drop = [
        column
        for column in grid.columns
        if as_text(grid.iloc[0][column]) in _EXTRACT_META
    ]
    if not drop:
        return grid
    kept = grid.drop(columns=drop)
    kept.columns = range(kept.shape[1])
    return kept.reset_index(drop=True)


def _school_sheet(path: Path) -> str:
    found = []
    for name in sheet_names(path):
        frame = read_headed(path, name, 0)
        labels = {_header_key(column) for column in frame.columns}
        if "aun" in labels and "school number" in labels:
            found.append(name)
    if len(found) != 1:
        raise ValueError(f"{path.name} has school sheets {found or sheet_names(path)}")
    return found[0]


def _drop_blank_headers(path: Path, frame: pd.DataFrame) -> pd.DataFrame:
    """A cell with no header is not a published column."""
    keep = [column for column in frame.columns if not _UNNAMED.fullmatch(_header_key(column))]
    if not keep:
        raise ValueError(f"{path.name} has no header")
    return frame.loc[:, keep]


def _rename_school(path: Path, frame: pd.DataFrame, school_year: int) -> pd.DataFrame:
    ignored = (
        {_header_key(name) for name in SCHOOL_IGNORED_2020}
        if school_year == 2020
        else set()
    )
    mapping = {}
    unknown = []
    kept = []
    for column in frame.columns:
        key = _header_key(column)
        if key in ignored:
            continue
        target = SCHOOL_COLUMN.get(key)
        if target is None:
            unknown.append(str(column))
            continue
        mapping[column] = target
        kept.append(column)
    if unknown:
        raise ValueError(f"{path.name} has unknown columns {unknown}")
    renamed = frame.loc[:, kept].rename(columns=mapping)
    if renamed.columns.duplicated().any():
        names = renamed.columns[renamed.columns.duplicated()].tolist()
        raise ValueError(f"{path.name} repeats columns {names}")
    return renamed


def _school_number(values: pd.Series) -> pd.Series:
    """Digits only, without leading zeros. ``000007691`` and ``7691`` are one school."""
    codes = as_code(values)

    def one(value: object) -> object:
        if value is None or pd.isna(value):
            return pd.NA
        token = str(value)
        if token.isdigit():
            return token.lstrip("0") or "0"
        return token

    return codes.map(one).astype("string")


def _header_key(column: object) -> str:
    return re.sub(r"\s+", " ", str(column).replace("\n", " ")).strip().casefold()


def _county(value: object) -> object:
    text = as_text(value)
    if text is None:
        return pd.NA
    return text.title() if text.isupper() else text
