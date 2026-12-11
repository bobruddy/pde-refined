"""Multi-year AFR reference workbooks: function totals and object totals.

These are not the expenditure ledger. Each sheet is one row per LEA and one
column per function or per object, with a parent column beside its children.
A blank amount is absence. A published 0 is a row. The grand-total column is
not stored. Rows with no nine-digit AUN are not stored.

``parent_code`` is the nearest ancestor that is itself a column on that
sheet. The ancestor is the code formed by zeroing the rightmost non-zero
digit, then the next, until a published column matches. That is the prefix
rule ``refine._major_function`` uses, stopped at the closest published code
instead of the thousands digit. A top-level code has no parent. On the object
workbook that makes ``220`` and ``230`` children of ``200``.
"""

from __future__ import annotations

import re
from pathlib import Path

import pandas as pd

from pa_edu.codes import as_amount, as_code, read_grid, read_sheet, sheet_names

_SHEET_YEAR = re.compile(r"^(\d{4})-(\d{2})$")
_UNNAMED = re.compile(r"^Unnamed: \d+(?:\.\d+)?$")
_FUNCTION_CODE = re.compile(r"(?:^|\n|\s)(\d{4})\s*$")
_OBJECT_CODE = re.compile(r"^Object\s+(\d{3})\b", re.IGNORECASE)
_IDENTITY = frozenset({
    "ctg",
    "cat",
    "ctgy",
    "aun",
    "lea name",
    "school district",
    "county",
})
_FUNCTION_YEARS = tuple(range(2015, 2025))
_OBJECT_YEARS = tuple(range(2014, 2025))
_SPECS = {
    "afr-expdetail": {
        "table": "afr_function_total",
        "code": "function_code",
        "years": _FUNCTION_YEARS,
        "kind": "function",
    },
    "afr-majorobject": {
        "table": "afr_object_total",
        "code": "object_code",
        "years": _OBJECT_YEARS,
        "kind": "object",
    },
}


def parse_afr_reference(path: Path, document: dict) -> dict[str, pd.DataFrame]:
    spec = _SPECS.get(str(document.get("catalog_id") or ""))
    if spec is None:
        raise ValueError(f"{path.name} is not an AFR reference workbook")
    document_id = document.get("document_id")
    if not document_id:
        raise ValueError(f"{path.name} has no document_id")
    names = sheet_names(path)
    years = _require_years(path, names, spec["years"])
    frames = []
    for name in names:
        year = years[name]
        table = _read_table(path, name)
        codes = _code_columns(path, name, list(table.columns), spec["kind"])
        frames.append(_sheet_rows(table, codes, year, document_id, spec["code"]))
    present = [frame for frame in frames if not frame.empty]
    if not present:
        return {spec["table"]: _empty(spec["code"])}
    return {spec["table"]: pd.concat(present, ignore_index=True)}


def _require_years(path: Path, names: list[str], expected: tuple[int, ...]) -> dict[str, int]:
    found: dict[str, int] = {}
    for name in names:
        year = _sheet_year(name)
        if year is None or year not in expected:
            raise ValueError(f"{path.name} has unexpected sheet {name}")
        found[name] = year
    missing = [year for year in expected if year not in found.values()]
    if missing:
        labels = ", ".join(_year_label(year) for year in missing)
        raise ValueError(f"{path.name} is missing sheet {labels}")
    return found


def _sheet_year(name: str) -> int | None:
    match = _SHEET_YEAR.fullmatch(name.strip())
    if match is None:
        return None
    start = int(match.group(1))
    if int(match.group(2)) != (start + 1) % 100:
        return None
    return start


def _year_label(year: int) -> str:
    return f"{year}-{(year + 1) % 100:02d}"


def _read_table(path: Path, sheet: str) -> pd.DataFrame:
    """The header row is the row that contains AUN.

    ``2015-16`` on the function workbook leaves cell A1 empty. ``Ctgy`` is the
    category label on ``2017-18`` and ``2018-19``. Both are still that header
    row. A title row above AUN is skipped.
    """
    frame = _with_headers(read_sheet(path, sheet))
    if _has_aun(frame.columns):
        return frame
    grid = read_grid(path, sheet)
    for index, row in grid.head(8).iterrows():
        labels = ["" if pd.isna(value) else str(value).strip() for value in row.tolist()]
        if not any(label.casefold() == "aun" for label in labels):
            continue
        headed = _with_headers(read_sheet(path, sheet, int(index)))
        if _has_aun(headed.columns):
            return headed
    raise ValueError(f"{path.name} sheet {sheet} has no header row")


def _with_headers(frame: pd.DataFrame) -> pd.DataFrame:
    frame = frame.copy()
    frame.columns = [str(column).strip() for column in frame.columns]
    return frame


def _has_aun(columns) -> bool:
    return any(str(column).strip().casefold() == "aun" for column in columns)


def _code_columns(path: Path, sheet: str, columns: list[str], kind: str) -> dict[str, str]:
    if len(columns) != len(set(columns)):
        repeated = [name for name in columns if columns.count(name) > 1][0]
        raise ValueError(f"{path.name} sheet {sheet} has unknown header {repeated!r}")
    found: dict[str, str] = {}
    pattern = _FUNCTION_CODE if kind == "function" else _OBJECT_CODE
    for index, label in enumerate(columns):
        folded = label.casefold()
        if folded in _IDENTITY:
            continue
        if index == 0 and _blank_header(label):
            continue
        if kind == "function" and folded == "total expenditures":
            continue
        if kind == "object" and folded == "total":
            continue
        match = pattern.search(label) if kind == "function" else pattern.match(label)
        if match is None:
            raise ValueError(f"{path.name} sheet {sheet} has unknown header {label!r}")
        code = match.group(1)
        if code in found:
            raise ValueError(f"{path.name} sheet {sheet} has unknown header {label!r}")
        found[code] = label
    if not found:
        raise ValueError(f"{path.name} sheet {sheet} has no code column")
    return found


def _blank_header(label: str) -> bool:
    return label == "" or _UNNAMED.fullmatch(label) is not None


def _sheet_rows(
    frame: pd.DataFrame,
    codes: dict[str, str],
    year: int,
    document_id: str,
    code_name: str,
) -> pd.DataFrame:
    aun_column = next(column for column in frame.columns if str(column).casefold() == "aun")
    aun = as_code(frame[aun_column], 9)
    keep = aun.str.fullmatch(r"\d{9}", na=False)
    frame = frame.loc[keep]
    aun = aun.loc[keep]
    parents = _parents(list(codes))
    pieces = []
    for code, column in codes.items():
        amount = as_amount(frame[column])
        filled = amount.notna()
        if not filled.any():
            continue
        parent = parents[code]
        pieces.append(pd.DataFrame({
            "aun": aun.loc[filled].to_numpy(),
            "school_year": year,
            code_name: code,
            "parent_code": pd.Series([parent] * int(filled.sum()), dtype="string"),
            "amount": amount.loc[filled].to_numpy(),
            "document_id": document_id,
        }))
    if not pieces:
        return _empty(code_name)
    return pd.concat(pieces, ignore_index=True)


def _parents(codes: list[str]) -> dict[str, str | None]:
    """Nearest published ancestor, or None for a top-level code."""
    published = set(codes)
    mapping = {}
    for code in codes:
        parent = None
        chars = list(code)
        for index in range(len(chars) - 1, 0, -1):
            if chars[index] == "0":
                continue
            chars[index] = "0"
            ancestor = "".join(chars)
            if ancestor in published:
                parent = ancestor
                break
        mapping[code] = parent
    return mapping


def _empty(code_name: str) -> pd.DataFrame:
    columns = ["aun", "school_year", code_name, "parent_code", "amount", "document_id"]
    return pd.DataFrame({column: pd.Series(dtype="object") for column in columns})
