"""Workbooks that produced one refined table.

``documents_for`` reads the table, then the raw index. A derived table with no
``document_id`` uses ``DERIVED_FEEDERS`` (the inputs in ``pa_edu/refine.py``).
``/sources/<table>.zip`` streams those retained files. Nothing else under
``data/raw`` is served.
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

import duckdb

from pa_edu.storage import load_index

TABLE_STEM = re.compile(r"[A-Za-z0-9_]+\Z")
ZIP_PATH = re.compile(r"/sources/([A-Za-z0-9_]+)\.zip\Z")
CHUNK = 8 * 1024
PERSONNEL_TABLES = frozenset({"professional_assignment", "professional_staff"})
_MISSING_NAME = "MISSING.txt"
# Tables with no document_id. The frames are the ones pa_edu/refine.py reads:
# _school(enrollment); _account from gfb_expenditure, afr_expenditure, and
# afr_expenditure_school, named from the chart; _revenue_account from
# afr_revenue and gfb_revenue, named from the chart; _chart_description_frame
# from the chart headings and paragraphs. `tables` contribute the documents of
# that parquet. `source_ids` contribute every raw-index record with that
# source_id. grade is not here: it is GRADE_LABELS in parse_enrollment.py.
DERIVED_FEEDERS: dict[str, dict[str, tuple[str, ...]]] = {
    "school": {"tables": ("enrollment",), "source_ids": ()},
    "account": {
        "tables": ("gfb_expenditure", "afr_expenditure", "afr_expenditure_school"),
        "source_ids": ("chart",),
    },
    "revenue_account": {
        "tables": ("afr_revenue", "gfb_revenue"),
        "source_ids": ("chart",),
    },
    "chart_description": {"tables": (), "source_ids": ("chart",)},
}


def documents_for(table_path: Path, data_dir: Path) -> list[dict]:
    """Source documents for this table, in catalog order.

    An empty list means nothing resolved (no feeder hit, all-null
    ``document_id``, or no index hit). Personnel tables use ``source_id``
    ``personnel`` and the ``school_year`` values in the table. Derived tables
    use ``DERIVED_FEEDERS``. Every other table uses its distinct
    ``document_id`` values. ``document`` is that case: each row is a document,
    and only ids present in the raw index are kept.
    """
    stem = _stem(table_path)
    if stem in PERSONNEL_TABLES:
        records = _personnel_records(table_path, data_dir)
    elif stem in DERIVED_FEEDERS:
        records = _derived_records(table_path, data_dir)
    else:
        records = _document_records(table_path, data_dir)
    rows = [_row(record, data_dir) for record in records]
    _entry_names(rows)
    return rows


def stream_zip(wfile, documents: list[dict]) -> None:
    """Write a stored zip to ``wfile`` without holding the archive.

    Each present file is copied ``CHUNK`` bytes at a time. A retained file
    that is not on disk is named in ``MISSING.txt`` instead of failing the
    download.
    """
    missing = [doc for doc in documents if doc.get("path") is None]
    with zipfile.ZipFile(wfile, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
        for doc in documents:
            path = doc.get("path")
            if path is None:
                continue
            info = zipfile.ZipInfo.from_file(path, arcname=doc["entry_name"], strict_timestamps=False)
            info.compress_type = zipfile.ZIP_STORED
            with path.open("rb") as src, archive.open(info, "w") as dest:
                while True:
                    block = src.read(CHUNK)
                    if not block:
                        break
                    dest.write(block)
        if missing:
            lines = [f"{doc['entry_name']}\t{doc['sha256']}" for doc in missing]
            archive.writestr(_MISSING_NAME, "\n".join(lines) + "\n")


def _stem(table_path: Path) -> str:
    name = table_path.name
    if name.endswith(".parquet"):
        return name[: -len(".parquet")]
    return name


def _personnel_records(table_path: Path, data_dir: Path) -> list[dict]:
    years = set(_years(table_path))
    if not years:
        return []
    chosen = []
    for record in _index_documents(data_dir):
        if record.get("source_id") != "personnel":
            continue
        if _as_int(record.get("school_year")) in years:
            chosen.append(record)
    return _sorted(chosen)


def _derived_records(table_path: Path, data_dir: Path) -> list[dict]:
    """Union of feeder documents. The request does not choose the files."""
    spec = DERIVED_FEEDERS[_stem(table_path)]
    refined = table_path.parent
    chosen: list[dict] = []
    seen: set[str] = set()
    for name in spec["tables"]:
        feeder = _sibling_parquet(refined, name)
        if feeder is None:
            continue
        for record in _document_records(feeder, data_dir):
            _take(chosen, seen, record)
    source_ids = set(spec["source_ids"])
    if source_ids:
        for record in _index_documents(data_dir):
            if str(record.get("source_id") or "") not in source_ids:
                continue
            _take(chosen, seen, record)
    return _sorted(chosen)


def _take(chosen: list[dict], seen: set[str], record: dict) -> None:
    document_id = str(record.get("document_id") or "")
    if not document_id or document_id in seen:
        return
    seen.add(document_id)
    chosen.append(record)


def _sibling_parquet(refined: Path, name: str) -> Path | None:
    """A feeder parquet beside the table, and not a path outside that directory."""
    if not TABLE_STEM.fullmatch(name):
        return None
    try:
        file = (refined / f"{name}.parquet").resolve()
        root = refined.resolve()
    except (OSError, ValueError):
        return None
    if file.parent != root or not file.is_file():
        return None
    return file


def _document_records(table_path: Path, data_dir: Path) -> list[dict]:
    wanted = set(_document_ids(table_path))
    if not wanted:
        return []
    chosen = []
    for record in _index_documents(data_dir):
        if str(record.get("document_id") or "") in wanted:
            chosen.append(record)
    return _sorted(chosen)


def _index_documents(data_dir: Path) -> list[dict]:
    index = load_index(data_dir)
    documents = index.get("documents") or {}
    if not isinstance(documents, dict):
        return []
    return [record for record in documents.values() if isinstance(record, dict)]


def _sorted(records: list[dict]) -> list[dict]:
    return sorted(records, key=lambda record: (
        str(record.get("catalog_id") or ""),
        str(record.get("filename") or ""),
        str(record.get("document_id") or ""),
    ))


def _row(record: dict, data_dir: Path) -> dict:
    path = _retained_path(record, data_dir)
    size = None
    if path is not None:
        size = path.stat().st_size
    school_year = _as_int(record.get("school_year"))
    return {
        "document_id": str(record.get("document_id") or ""),
        "catalog_id": str(record.get("catalog_id") or ""),
        "school_year": school_year,
        "filename": str(record.get("filename") or ""),
        "size": size,
        "sha256": str(record.get("sha256") or ""),
        "source_url": str(record.get("source_url") or ""),
        "page_url": str(record.get("page_url") or ""),
        "path": path,
    }


def _entry_names(rows: list[dict]) -> None:
    used: set[str] = set()
    for row in rows:
        base = f"{_label(row['catalog_id'], 'document')}--{_label(row['filename'], 'download')}"
        name = base
        if name in used:
            suffix = row["sha256"][:12] or "dup"
            name = f"{base}--{suffix}"
            while name in used:
                name = f"{name}-2"
        used.add(name)
        row["entry_name"] = name


def _label(value: str, fallback: str) -> str:
    text = value.replace("\\", "/").split("/")[-1].strip()
    if text in {"", ".", ".."}:
        return fallback
    return text


def _retained_path(record: dict, data_dir: Path) -> Path | None:
    """The index path when it is a file inside ``data/raw``. Otherwise absent."""
    recorded = record.get("path")
    if not recorded:
        return None
    candidate = Path(str(recorded))
    if not candidate.is_absolute():
        candidate = data_dir / candidate
    raw_root = (data_dir / "raw").resolve()
    try:
        resolved = candidate.resolve()
    except (OSError, ValueError):
        return None
    if not resolved.is_file():
        return None
    try:
        resolved.relative_to(raw_root)
    except ValueError:
        return None
    return resolved


def _document_ids(table_path: Path) -> list[str]:
    connection = duckdb.connect()
    try:
        if "document_id" not in _columns(connection, table_path):
            return []
        rows = connection.execute(
            "SELECT DISTINCT document_id FROM read_parquet(?) WHERE document_id IS NOT NULL",
            [str(table_path)],
        ).fetchall()
    finally:
        connection.close()
    found = []
    for (value,) in rows:
        text = _as_id(value)
        if text:
            found.append(text)
    return found


def _years(table_path: Path) -> list[int]:
    connection = duckdb.connect()
    try:
        if "school_year" not in _columns(connection, table_path):
            return []
        rows = connection.execute(
            "SELECT DISTINCT school_year FROM read_parquet(?) WHERE school_year IS NOT NULL",
            [str(table_path)],
        ).fetchall()
    finally:
        connection.close()
    found = []
    for (value,) in rows:
        year = _as_int(value)
        if year is not None:
            found.append(year)
    return found


def _columns(connection, table_path: Path) -> set[str]:
    described = connection.execute(
        "DESCRIBE SELECT * FROM read_parquet(?)",
        [str(table_path)],
    ).fetchall()
    return {str(row[0]) for row in described}


def _as_id(value: object) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float):
        return None
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none"}:
        return None
    return text


def _as_int(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float):
        if value != value or value != int(value):
            return None
        return int(value)
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
