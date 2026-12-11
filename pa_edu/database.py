"""Write the DuckDB files: views over the refined parquet.

One writer makes both files. ``sql/model.sql`` and then ``sql/portal.sql`` are
applied, and ``dataset`` is added. Only the place the parquet is read from
changes.

* local: ``data/pde.duckdb``, views over ``data/refined``.
* downloadable: ``data/download/pde.duckdb``, views over ``PDE_PARQUET_URL``.
  Written only when that variable is set. Column types come from the local
  parquet, so the file can be built before the URLs answer.

The files hold views, not table bodies.
"""

from __future__ import annotations

import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import duckdb

from pa_edu.common import ROOT

SCHEMA_VERSION = 2
PARQUET_URL_ENV = "PDE_PARQUET_URL"
LOCAL_PREFIX = "data/refined"
DATABASE_NAME = "pde.duckdb"

_READ = re.compile(r"read_parquet\('data/refined/([A-Za-z0-9_]+)\.parquet'\)")
_NAME = re.compile(r"[A-Za-z0-9_]+")


def parquet_url() -> str:
    """The public refined directory from ``PDE_PARQUET_URL``, or ''. No trailing slash."""
    return os.environ.get(PARQUET_URL_ENV, "").strip().rstrip("/")


def download_path(data_dir: Path) -> Path:
    return data_dir / "download" / DATABASE_NAME


def git_sha() -> str:
    """``PDE_GIT_SHA``, else ``git rev-parse HEAD`` in a checkout, else ''."""
    sha = os.environ.get("PDE_GIT_SHA", "").strip()
    if sha:
        return sha
    if not (ROOT / ".git").exists():
        return ""
    try:
        result = subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip()


def database_sql(base: str, schemas: dict[str, str] | None = None) -> str:
    """``model.sql``, ``portal.sql``, and ``dataset``, with parquet read from ``base``.

    ``base`` is a directory or a URL with no trailing slash. ``schemas`` maps a
    table to a DuckDB ``MAP { ... }`` of column types, so a view can be created
    before the file it names is being served.
    """
    model = (ROOT / "sql" / "model.sql").read_text()
    found = len(_READ.findall(model))
    if not found or found != model.count(LOCAL_PREFIX):
        raise RuntimeError("sql/model.sql reads a parquet path this writer does not rewrite")

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        clause = ""
        if schemas is not None:
            if name not in schemas:
                raise RuntimeError(f"{name} has no column schema")
            clause = f", schema={schemas[name]}"
        return f"read_parquet({_quote(f'{base}/{name}.parquet')}{clause})"

    model = _READ.sub(replace, model)
    portal = (ROOT / "sql" / "portal.sql").read_text()
    return "\n".join([model, portal, dataset_sql()])


def dataset_sql(*, now: datetime | None = None, sha: str | None = None) -> str:
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M:%S")
    sha = git_sha() if sha is None else sha
    return (
        "CREATE OR REPLACE VIEW dataset AS\n"
        f"SELECT {SCHEMA_VERSION}::INTEGER AS schema_version,\n"
        f"       {_quote(sha)}::VARCHAR AS git_sha,\n"
        f"       TIMESTAMP {_quote(stamp)} AS refined_at;\n"
    )


def write_local(database: Path, refined: Path) -> None:
    """Views over the local parquet directory. Replaces views in an existing file."""
    database.parent.mkdir(parents=True, exist_ok=True)
    connection = duckdb.connect(str(database))
    try:
        connection.execute(database_sql(refined.resolve().as_posix()))
    finally:
        connection.close()


def write_download(database: Path, refined: Path, base: str) -> None:
    """Views over ``base`` (a URL). Types come from ``refined``. Replaced by rename."""
    base = base.rstrip("/")
    if not base.startswith(("http://", "https://")):
        raise RuntimeError(f"{PARQUET_URL_ENV} must be an http(s) URL, got {base!r}")
    schemas = column_schemas(refined)
    database.parent.mkdir(parents=True, exist_ok=True)
    temporary = database.with_name(f".{database.name}.tmp")
    _remove(temporary)
    connection = duckdb.connect(str(temporary))
    try:
        _load_httpfs(connection)
        connection.execute(database_sql(base, schemas))
    except Exception:
        connection.close()
        _remove(temporary)
        raise
    connection.close()
    _remove(Path(str(temporary) + ".wal"))
    os.replace(temporary, database)


def write_databases(data_dir: Path, refined: Path | None = None) -> None:
    """Write the local file, and the downloadable one when ``PDE_PARQUET_URL`` is set.

    A locked local file is reported and left alone. The parquet is already good.
    Any other I/O error is raised, so a half-built file is never recorded as a good run.
    """
    refined = refined or data_dir / "refined"
    database = data_dir / DATABASE_NAME
    try:
        write_local(database, refined)
    except duckdb.IOException as error:
        if "lock" not in str(error).lower():
            raise
        print(f"parquet written; could not refresh {database}: {error}")
    else:
        print(f"wrote {database}")
    base = parquet_url()
    if not base:
        return
    target = download_path(data_dir)
    write_download(target, refined, base)
    print(f"wrote {target} (views read {base})")


def column_schemas(refined: Path) -> dict[str, str]:
    """``MAP { ... }`` of column types for every parquet file in ``refined``."""
    connection = duckdb.connect()
    try:
        schemas = {}
        for path in sorted(refined.glob("*.parquet")):
            if not _NAME.fullmatch(path.stem):
                continue
            rows = connection.execute("DESCRIBE SELECT * FROM read_parquet(?)", [str(path)]).fetchall()
            if not rows:
                raise RuntimeError(f"{path.name} has no columns")
            entries = [
                f"{_quote(str(name))}: {{'name': {_quote(str(name))}, 'type': {_quote(str(kind))}, 'default_value': NULL}}"
                for name, kind, *_rest in rows
            ]
            schemas[path.stem] = "MAP {" + ", ".join(entries) + "}"
        return schemas
    finally:
        connection.close()


def _load_httpfs(connection: duckdb.DuckDBPyConnection) -> None:
    try:
        connection.execute("LOAD httpfs")
    except duckdb.Error:
        connection.execute("INSTALL httpfs")
        connection.execute("LOAD httpfs")


def _remove(path: Path) -> None:
    path.unlink(missing_ok=True)


def _quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"
