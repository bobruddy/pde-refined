"""Public-school October 1 economically disadvantaged (low-income) enrollment.

PDE publishes a separate “Percent Low Income” workbook on the enrollment page.
LEA sheets carry submitting AUN, total enrollment, low-income enrollment, and
the published low-income share (`enrollment_low_income`).

School sheets are a different grain (`enrollment_low_income_school`). The
`LI>30%` sheet is a subset of the school sheet and is not stored. School rows
and LEA rows are never added together.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from pa_edu.codes import as_amount, as_code, as_text, read_grid, sheet_names
from pa_edu.parse_enrollment import _school_number


def parse_low_income(path: Path, document: dict) -> dict[str, pd.DataFrame]:
    school = parse_low_income_school(path, document)
    year = int(document["school_year"])
    # 2005–2007 publish a school percent only. They have no LEA sheet.
    if year < 2008:
        return {"enrollment_low_income_school": school}
    frame = _lea_table(path)
    document_id = document["document_id"]
    low = as_amount(frame["low_income_enrollment"])
    total = as_amount(frame["total_enrollment"])
    pct = as_amount(frame["pct_low_income"])
    rows: list[dict] = []
    seen: set[str] = set()
    for index, count in low.items():
        aun = frame["aun"].at[index]
        if aun is None or pd.isna(aun):
            continue
        aun = str(aun)
        if pd.isna(count):
            continue
        if aun in seen:
            raise ValueError(f"{path.name} repeats AUN {aun} on the LEA low-income sheet")
        seen.add(aun)
        total_count = total.at[index]
        pct_value = pct.at[index]
        rows.append(
            {
                "aun": aun,
                "school_year": year,
                "lea_name": frame["lea_name"].at[index],
                "lea_type": frame["lea_type"].at[index],
                "low_income_enrollment": int(round(float(count))),
                "total_enrollment": None if pd.isna(total_count) else int(round(float(total_count))),
                "pct_low_income": None if pd.isna(pct_value) else _as_percent(float(pct_value)),
                "document_id": document_id,
            }
        )
    if not rows:
        raise ValueError(f"{path.name} has no LEA low-income rows")
    return {
        "enrollment_low_income": pd.DataFrame(rows),
        "enrollment_low_income_school": school,
    }


def _lea_table(path: Path) -> pd.DataFrame:
    last_error: Exception | None = None
    for name in sheet_names(path):
        if not _is_lea_sheet(name):
            continue
        try:
            return _read_lea_sheet(path, name)
        except ValueError as error:
            last_error = error
            continue
    raise ValueError(last_error or f"{path.name} has no LEA low-income sheet")


def _is_lea_sheet(name: str) -> bool:
    folded = name.casefold()
    if "school" in folded:
        return False
    return "by lea" in folded or folded.endswith("lea") or "lea-2" in folded


def _read_lea_sheet(path: Path, sheet: str) -> pd.DataFrame:
    raw = read_grid(path, sheet)
    header_index = None
    for index, row in raw.iterrows():
        labels = [_label(value) for value in row.tolist()]
        if any(label in {"aun", "submitting aun"} for label in labels):
            header_index = int(index)
            break
    if header_index is None:
        raise ValueError(f"{path.name} sheet {sheet} has no AUN header")
    columns = [_label(value) or f"col_{position}" for position, value in enumerate(raw.iloc[header_index].tolist())]
    frame = raw.iloc[header_index + 1 :].copy()
    frame.columns = columns
    frame = frame.loc[:, ~pd.Index(frame.columns).duplicated()].copy()
    aun_column = _column(frame, {"aun", "submitting aun"})
    name_column = _column(frame, {"lea", "lea name"})
    type_column = _column(frame, {"lea type"})
    total_column = _column(frame, {"total enrollment"})
    low_column = _column(frame, {"low income enrollment", "low-income enrollment"})
    pct_column = _column(
        frame,
        {
            "percent of enrollment from low income families",
            "percent of enrollment from low-income families",
        },
        contains=("percent", "low"),
    )
    if aun_column is None or low_column is None:
        raise ValueError(f"{path.name} sheet {sheet} missing AUN or low-income enrollment")
    out = pd.DataFrame(
        {
            "aun": as_code(frame[aun_column], 9),
            "lea_name": frame[name_column].map(as_text) if name_column else pd.NA,
            "lea_type": frame[type_column].map(as_text) if type_column else pd.NA,
            "total_enrollment": frame[total_column] if total_column else pd.NA,
            "low_income_enrollment": frame[low_column],
            "pct_low_income": frame[pct_column] if pct_column else pd.NA,
        }
    )
    return out.loc[out["aun"].notna()].reset_index(drop=True)


def _column(
    frame: pd.DataFrame,
    exact: set[str],
    contains: tuple[str, ...] | None = None,
) -> str | None:
    for column in frame.columns:
        label = str(column).casefold().strip()
        if label in exact:
            return column
    if contains:
        found = [
            column
            for column in frame.columns
            if all(token in str(column).casefold() for token in contains)
        ]
        if len(found) == 1:
            return found[0]
    return None


def _label(value: object) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return str(value).replace("\xa0", " ").strip().casefold()


def _as_percent(value: float) -> float:
    """Workbook cells are usually a fraction (0.0712); normalize to 0–100."""
    if 0 <= value <= 1:
        return round(value * 100, 4)
    return float(value)


# Blank is null. Any other non-numeric text is null only when it is listed here.
# A string that is not listed raises.
#   Not Submitted by LEA   (2007 percent cells)
#   26*  27*  29*  36*  37*  38*  51*   (footnote counts, 2021–2023)
_NULL_TEXT = frozenset({
    "Not Submitted by LEA",
    "26*",
    "27*",
    "29*",
    "36*",
    "37*",
    "38*",
    "51*",
})

# low-income-2025, sheet "2026 LIP by School": one unnamed column at position 9.
# Stray values in that column (for example 0.0011) have no published header and are not stored.
_UNNAMED_2025 = ("low-income-2025", 9)

# School Location is the 2005 column. It is a published header and it is not stored.
_HEADER_FIELD = {
    "aun": "aun",
    "submitting aun": "aun",
    "lea": "lea_name",
    "lea name": "lea_name",
    "lea type": "lea_type",
    "school number": "school_number",
    "school code": "school_number",
    "school": "school_name",
    "school name": "school_name",
    "school location": None,
    "total enrollment": "total_enrollment",
    "low income enrollment": "low_income_enrollment",
    "low-income enrollment": "low_income_enrollment",
    "percent": "pct_low_income",
    "low income percent": "pct_low_income",
    "percent of enrollment from low income families": "pct_low_income",
    "percent of enrollment from low-income families": "pct_low_income",
}
_REQUIRED = ("aun", "school_number", "pct_low_income")


def parse_low_income_school(path: Path, document: dict) -> pd.DataFrame:
    """One row per school. Counts the file does not publish stay null."""
    sheet, header_index, columns, raw = school_layout(path, document)
    year = int(document["school_year"])
    document_id = document["document_id"]
    data = raw.iloc[header_index + 1 :]
    aun = as_code(data.iloc[:, columns["aun"]], 9)
    school = _school_number(data.iloc[:, columns["school_number"]])
    keep = aun.str.fullmatch(r"\d{9}", na=False)
    rows: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for index in data.index[keep.to_numpy()]:
        aun_value = str(aun.at[index])
        school_value = school.at[index]
        if school_value is None or pd.isna(school_value):
            raise ValueError(f"{path.name} sheet {sheet} has AUN {aun_value} with no school number")
        school_value = str(school_value)
        key = (aun_value, school_value)
        if key in seen:
            raise ValueError(
                f"{path.name} sheet {sheet} repeats AUN {aun_value} school {school_value}"
            )
        seen.add(key)
        source = data.loc[index]
        rows.append(
            {
                "aun": aun_value,
                "school_number": school_value,
                "school_year": year,
                "lea_name": _optional_text(source, columns, "lea_name"),
                "lea_type": _optional_text(source, columns, "lea_type"),
                "school_name": _optional_text(source, columns, "school_name"),
                "total_enrollment": _optional_count(source, columns, "total_enrollment", path, sheet),
                "low_income_enrollment": _optional_count(
                    source, columns, "low_income_enrollment", path, sheet
                ),
                "pct_low_income": percent_cell(source.iloc[columns["pct_low_income"]], year, path, sheet),
                "document_id": document_id,
            }
        )
    if not rows:
        raise ValueError(f"{path.name} sheet {sheet} has no school low-income rows")
    return pd.DataFrame(rows)


def school_sheet_name(path: Path) -> str:
    """The one school sheet. ``LI>30%`` sheets are not this sheet."""
    matches = [name for name in sheet_names(path) if _is_school_sheet(name)]
    if not matches:
        raise ValueError(f"{path.name} has no school low-income sheet")
    if len(matches) > 1:
        raise ValueError(f"{path.name} has more than one school low-income sheet: {matches}")
    return matches[0]


def school_layout(
    path: Path, document: dict
) -> tuple[str, int, dict[str, int], pd.DataFrame]:
    """Sheet name, header row, field-to-column index, and the headerless grid."""
    sheet = school_sheet_name(path)
    raw = read_grid(path, sheet)
    header_index = None
    labels: list[str] = []
    for index, row in raw.iterrows():
        labels = [_label(value) for value in row.tolist()]
        if any(label in {"aun", "submitting aun"} for label in labels):
            header_index = int(index)
            break
    if header_index is None:
        raise ValueError(f"{path.name} sheet {sheet} has no AUN header")
    columns = _school_columns(path, sheet, labels, document)
    return sheet, header_index, columns, raw


def percent_cell(value: object, year: int, path: Path, sheet: str) -> float | None:
    """0–100. 2008 and later scale a workbook fraction. 2005–2007 are already 0–100."""
    number = _numeric_cell(value, path, sheet, "percent")
    if number is None:
        return None
    if int(year) <= 2007:
        return float(number)
    return _as_percent(float(number))


def count_cell(value: object, path: Path, sheet: str, column: str) -> int | None:
    """A published count. Zero stays zero. Blank and listed non-numeric text are null."""
    number = _numeric_cell(value, path, sheet, column)
    if number is None:
        return None
    return int(round(float(number)))


def _is_school_sheet(name: str) -> bool:
    folded = name.casefold()
    if ">" in folded or "30%" in folded:
        return False
    return "by school" in folded or "public sch" in folded


def _school_columns(path: Path, sheet: str, labels: list[str], document: dict) -> dict[str, int]:
    found: dict[str, int] = {}
    catalog_id = document.get("catalog_id")
    for position, label in enumerate(labels, start=1):
        if not label:
            if (catalog_id, position) == _UNNAMED_2025:
                continue
            raise ValueError(f"{path.name} sheet {sheet} has an unknown header at position {position}")
        if label not in _HEADER_FIELD:
            raise ValueError(f"{path.name} sheet {sheet} has unknown header {label!r}")
        field = _HEADER_FIELD[label]
        if field is None:
            continue
        if field in found:
            raise ValueError(f"{path.name} sheet {sheet} repeats header {label!r}")
        found[field] = position - 1
    missing = [name for name in _REQUIRED if name not in found]
    if missing:
        raise ValueError(f"{path.name} sheet {sheet} is missing {missing}")
    return found


def _optional_text(source: pd.Series, columns: dict[str, int], field: str) -> str | None:
    if field not in columns:
        return None
    return as_text(source.iloc[columns[field]])


def _optional_count(
    source: pd.Series,
    columns: dict[str, int],
    field: str,
    path: Path,
    sheet: str,
) -> int | None:
    if field not in columns:
        return None
    return count_cell(source.iloc[columns[field]], path, sheet, field)


def _numeric_cell(value: object, path: Path, sheet: str, column: str) -> float | None:
    if _blank(value):
        return None
    if isinstance(value, str):
        text = value.strip()
        if text in _NULL_TEXT:
            return None
        try:
            return float(text)
        except ValueError:
            raise ValueError(
                f"{path.name} sheet {sheet} column {column} has non-numeric text {text!r}"
            ) from None
    if isinstance(value, bool):
        raise ValueError(f"{path.name} sheet {sheet} column {column} has non-numeric text {value!r}")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(
            f"{path.name} sheet {sheet} column {column} has non-numeric text {value!r}"
        ) from None
    if pd.isna(number):
        return None
    return number


def _blank(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    try:
        return bool(pd.isna(value))
    except TypeError:
        return False
