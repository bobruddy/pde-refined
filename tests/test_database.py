"""The local and downloadable DuckDB files, built by one writer."""

import json
import os
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

import duckdb
import pandas as pd
import pytest

from pa_edu.codes import empty_frame
from pa_edu.common import write_parquet
from pa_edu.database import (
    PARQUET_URL_ENV,
    SCHEMA_VERSION,
    database_sql,
    dataset_sql,
    download_path,
    write_databases,
)
from pa_edu.refine import COLUMNS
from pa_edu.serve import Handler


def _fixture(refined: Path) -> None:
    """Every refined table, empty, then a few rows to query."""
    refined.mkdir(parents=True)
    for name in COLUMNS:
        write_parquet(empty_frame(COLUMNS[name]), refined / f"{name}.parquet")
    document = empty_frame(COLUMNS["document"])
    document.loc[0] = {**{c: None for c in document.columns}, "document_id": "doc-1", "source_url": "https://example.test/afr.xlsx"}
    write_parquet(document, refined / "document.parquet")
    lea = empty_frame(COLUMNS["lea"])
    lea.loc[0] = {**{c: None for c in lea.columns}, "aun": "101260303", "lea_name": "Test SD"}
    write_parquet(lea, refined / "lea.parquet")
    afr = empty_frame(COLUMNS["afr_expenditure"])
    afr.loc[0] = {**{c: None for c in afr.columns}, "aun": "101260303", "school_year": 2024, "fund_code": "10", "total_amount": 7.0, "document_id": "doc-1"}
    afr.loc[1] = {**{c: None for c in afr.columns}, "aun": "101260303", "school_year": 2024, "fund_code": "20", "total_amount": 100.0, "document_id": "doc-1"}
    write_parquet(afr, refined / "afr_expenditure.parquet")
    school = empty_frame(COLUMNS["assessment_result_school"])
    for index, (published, advanced, proficient) in enumerate([(55.5, 10.0, 20.0), (None, 10.0, 20.0), (None, None, 20.0)]):
        school.loc[index] = {
            **{c: None for c in school.columns},
            "aun": "101260303",
            "school_number": f"000{index}",
            "pct_proficient_and_above": published,
            "pct_advanced": advanced,
            "pct_proficient": proficient,
        }
    write_parquet(school, refined / "assessment_result_school.parquet")


def _data(tmp_path: Path) -> tuple[Path, Path]:
    data = tmp_path / "data"
    refined = data / "refined"
    _fixture(refined)
    return data, refined


def test_local_file_reads_parquet_and_cites_the_document(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv(PARQUET_URL_ENV, raising=False)
    data, refined = _data(tmp_path)
    write_databases(data, refined)
    assert not download_path(data).exists()
    connection = duckdb.connect(str(data / "pde.duckdb"), read_only=True)
    try:
        total, source = connection.execute(
            """
            SELECT sum(total_amount), any_value(source_url)
            FROM afr_general_fund JOIN document USING (document_id)
            """
        ).fetchone()
        assert total == 7.0
        assert source == "https://example.test/afr.xlsx"
        assert connection.execute("SELECT typeof(aun) FROM afr_general_fund LIMIT 1").fetchone()[0] == "VARCHAR"
        assert connection.execute("SELECT aun FROM afr_general_fund").fetchone()[0] == "101260303"
        version, sha, refined_at = connection.execute("SELECT schema_version, git_sha, refined_at FROM dataset").fetchone()
        assert version == SCHEMA_VERSION == 1
        assert isinstance(sha, str)
        assert refined_at is not None
        assert connection.execute("SELECT count(*) FROM dataset").fetchone()[0] == 1
    finally:
        connection.close()


def test_combined_percent_is_kept_or_filled_from_its_parts(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv(PARQUET_URL_ENV, raising=False)
    data, refined = _data(tmp_path)
    write_databases(data, refined)
    connection = duckdb.connect(str(data / "pde.duckdb"), read_only=True)
    try:
        rows = connection.execute(
            "SELECT school_number, pct_proficient_and_above FROM assessment_result_school ORDER BY school_number"
        ).fetchall()
    finally:
        connection.close()
    assert rows == [("0000", 55.5), ("0001", 30.0), ("0002", None)]
    stored = pd.read_parquet(refined / "assessment_result_school.parquet")
    assert stored["pct_proficient_and_above"].isna().tolist() == [False, True, True]


def test_dataset_uses_pde_git_sha(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PDE_GIT_SHA", "abc123")
    monkeypatch.delenv(PARQUET_URL_ENV, raising=False)
    data, refined = _data(tmp_path)
    write_databases(data, refined)
    connection = duckdb.connect(str(data / "pde.duckdb"), read_only=True)
    try:
        assert connection.execute("SELECT git_sha FROM dataset").fetchone()[0] == "abc123"
    finally:
        connection.close()
    assert "abc123" in dataset_sql()


def test_both_files_share_one_view_text_apart_from_the_parquet_location(tmp_path: Path) -> None:
    refined = tmp_path / "refined"
    _fixture(refined)
    local = database_sql(refined.as_posix())
    remote = database_sql("http://127.0.0.1:1/refined")
    assert "data/refined" not in local
    assert "http://127.0.0.1:1/refined/lea.parquet" in remote
    strip = lambda text, base: [line for line in text.replace(base, "BASE").splitlines() if "refined_at" not in line]
    assert strip(local, refined.as_posix()) == strip(remote, "http://127.0.0.1:1/refined")


def _serve(directory: Path) -> tuple[ThreadingHTTPServer, int]:
    Handler.root = directory
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def test_downloadable_file_names_the_configured_url_and_serves(tmp_path: Path, monkeypatch) -> None:
    data, refined = _data(tmp_path)
    server, port = _serve(refined)
    base = f"http://127.0.0.1:{port}/refined"
    monkeypatch.setenv(PARQUET_URL_ENV, base + "/")
    try:
        # Not built yet: the route is 404.
        with pytest.raises(Exception) as missing:
            urlopen(f"http://127.0.0.1:{port}/pde.duckdb")
        assert getattr(missing.value, "code", None) == 404

        write_databases(data, refined)
        target = download_path(data)
        assert target == data / "download" / "pde.duckdb"
        assert target.is_file()
        assert not list(target.parent.glob(".*.tmp*"))

        # The file stores views that name the URL, not table bodies.
        inspect = duckdb.connect(str(target), read_only=True)
        try:
            sql = inspect.execute("SELECT sql FROM duckdb_views() WHERE view_name = 'afr_expenditure'").fetchone()[0]
        finally:
            inspect.close()
        assert f"{base}/afr_expenditure.parquet" in sql
        assert os.path.getsize(target) < 5_000_000

        # Download it through the service, then query through the downloaded copy.
        body = urlopen(f"http://127.0.0.1:{port}/pde.duckdb").read()
        assert body == target.read_bytes()
        copy = tmp_path / "copy" / "pde.duckdb"
        copy.parent.mkdir()
        copy.write_bytes(body)
        query = duckdb.connect(str(copy), read_only=True)
        try:
            total, aun, source = query.execute(
                """
                SELECT sum(total_amount), any_value(aun), any_value(source_url)
                FROM afr_general_fund JOIN document USING (document_id)
                """
            ).fetchone()
            assert (total, aun, source) == (7.0, "101260303", "https://example.test/afr.xlsx")
            assert query.execute("SELECT schema_version FROM dataset").fetchone()[0] == 1
        finally:
            query.close()

        # Workbooks and extracts stay off the port.
        (data / "raw").mkdir()
        (data / "raw" / "index.json").write_text("WORKBOOK-SENTINEL")
        for path in ("/raw/index.json", "/download/pde.duckdb", "/refined/../raw/index.json", "/status/runs.json"):
            with pytest.raises(Exception) as error:
                urlopen(f"http://127.0.0.1:{port}{path}")
            assert getattr(error.value, "code", None) == 404
        assert json.loads(urlopen(f"http://127.0.0.1:{port}/refined/").read())["tables"]
    finally:
        server.shutdown()


def test_a_parquet_url_must_be_http(tmp_path: Path, monkeypatch) -> None:
    data, refined = _data(tmp_path)
    monkeypatch.setenv(PARQUET_URL_ENV, "/var/pde/refined")
    with pytest.raises(RuntimeError, match="http"):
        write_databases(data, refined)
    assert not download_path(data).exists()


def test_locked_local_file_is_reported_and_the_download_is_still_written(tmp_path: Path, monkeypatch, capsys) -> None:
    import pa_edu.database as database

    data, refined = _data(tmp_path)
    server, port = _serve(refined)
    monkeypatch.setenv(PARQUET_URL_ENV, f"http://127.0.0.1:{port}/refined")

    def locked(path, directory):
        raise duckdb.IOException("Could not set lock on file")

    monkeypatch.setattr(database, "write_local", locked)
    try:
        write_databases(data, refined)
    finally:
        server.shutdown()
    assert "could not refresh" in capsys.readouterr().out
    assert (refined / "afr_expenditure.parquet").exists()
    assert download_path(data).is_file()


def test_other_io_errors_are_not_swallowed_as_locks(tmp_path: Path, monkeypatch) -> None:
    import pa_edu.database as database

    monkeypatch.delenv(PARQUET_URL_ENV, raising=False)
    data, refined = _data(tmp_path)
    write_databases(data, refined)
    (refined / "lea.parquet").unlink()
    with pytest.raises(duckdb.IOException):
        write_databases(data, refined)
    monkeypatch.setattr(database, "write_local", lambda path, directory: (_ for _ in ()).throw(duckdb.IOException("Could not set lock on file")))
    write_databases(data, refined)
