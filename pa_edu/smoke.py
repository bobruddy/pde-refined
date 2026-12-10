"""Check a running data service from the inside: tables, status, and the download.

Run in the container after ``refine``, ``personnel``, and ``check``:
``python -m pa_edu.smoke``. It reads ``PDE_PARQUET_URL`` (the public refined
directory of this service), lists the tables, downloads ``/pde.duckdb`` through
that URL, and queries it. Exit status is non-zero when anything is missing.
"""

from __future__ import annotations

import json
import sys
import tempfile
import urllib.request
from pathlib import Path

import duckdb

from pa_edu.database import SCHEMA_VERSION, parquet_url
from pa_edu.refine import COLUMNS


def _get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as response:
        return response.read()


def smoke(refined_url: str) -> list[str]:
    """Return a list of problems. Empty means the service is whole."""
    problems: list[str] = []
    root = refined_url.rstrip("/").removesuffix("/refined")

    listed = set(json.loads(_get(f"{root}/refined/"))["tables"])
    missing = sorted(f"{name}.parquet" for name in COLUMNS if f"{name}.parquet" not in listed)
    if missing:
        problems.append(f"tables not served: {', '.join(missing)}")

    report = json.loads(_get(f"{root}/status.json"))
    if not isinstance(report, dict):
        problems.append("status.json is not an object")

    with tempfile.TemporaryDirectory(prefix="pde-smoke-") as directory:
        database = Path(directory) / "pde.duckdb"
        database.write_bytes(_get(f"{root}/pde.duckdb"))
        connection = duckdb.connect(str(database), read_only=True)
        try:
            rows = connection.execute("SELECT schema_version, git_sha, refined_at FROM dataset").fetchall()
            if len(rows) != 1 or rows[0][0] != SCHEMA_VERSION:
                problems.append(f"dataset view is wrong: {rows}")
            leas = connection.execute("SELECT count(*) FROM lea").fetchone()[0]
            if not leas:
                problems.append("lea has no rows through the downloaded file")
            kind = connection.execute("SELECT typeof(aun) FROM lea LIMIT 1").fetchone()
            if kind and kind[0] != "VARCHAR":
                problems.append(f"lea.aun is {kind[0]}, not text")
            cited = connection.execute(
                """
                SELECT count(*), count(d.source_url)
                FROM afr_expenditure AS a
                LEFT JOIN document AS d USING (document_id)
                """
            ).fetchone()
            if not cited[0]:
                problems.append("afr_expenditure has no rows")
            elif cited[0] != cited[1]:
                problems.append(f"{cited[0] - cited[1]} afr_expenditure rows do not cite a document")
        except duckdb.Error as error:
            problems.append(f"query through the downloaded file failed: {error}")
        finally:
            connection.close()
    return problems


def main() -> None:
    url = parquet_url()
    if not url:
        raise SystemExit("PDE_PARQUET_URL is not set")
    problems = smoke(url)
    if problems:
        for problem in problems:
            print(f"smoke: {problem}", file=sys.stderr)
        raise SystemExit(1)
    print(f"smoke ok: {url}")


if __name__ == "__main__":
    main()
