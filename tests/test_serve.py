"""The data service serves refined Parquet, source-workbook zips, and a status page."""

import hashlib
import io
import json
import os
import threading
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pandas as pd

from pa_edu.catalog import CatalogEntry
from pa_edu.serve import Handler, resolve_refined
from pa_edu.sources import CHUNK, DERIVED_FEEDERS, documents_for
from pa_edu.storage import load_index, save_index, store_bytes


def _server(directory: Path) -> tuple[ThreadingHTTPServer, int]:
    Handler.root = directory
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_address[1]


def test_range_requests_and_raw_files_stay_unserved(tmp_path: Path, monkeypatch) -> None:
    refined = tmp_path / "refined"
    refined.mkdir()
    payload = b"abcdefghijklmnopqrstuvwxyz"
    (refined / "lea.parquet").write_bytes(payload)
    (refined / ".lea.parquet.tmp").write_bytes(b"partial")
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "index.json").write_text("WORKBOOK-SENTINEL")
    server, port = _server(refined)
    try:
        listing = json.loads(urlopen(f"http://127.0.0.1:{port}/refined/").read())
        assert listing["tables"] == ["lea.parquet"]
        whole = urlopen(f"http://127.0.0.1:{port}/refined/lea.parquet")
        assert whole.status == 200
        assert whole.headers["Accept-Ranges"] == "bytes"
        assert whole.read() == payload
        partial = urlopen(Request(
            f"http://127.0.0.1:{port}/refined/lea.parquet",
            headers={"Range": "bytes=0-3"},
        ))
        assert partial.status == 206
        assert partial.headers["Content-Range"] == f"bytes 0-3/{len(payload)}"
        assert partial.read() == payload[:4]
        for path in (
            "/raw/index.json",
            "/extract/sheet.parquet",
            "/refined/../raw/index.json",
            "/refined/.lea.parquet.tmp",
            "/status/runs.json",
        ):
            try:
                urlopen(f"http://127.0.0.1:{port}{path}")
            except Exception as error:
                assert getattr(error, "code", None) == 404
            else:
                raise AssertionError(f"{path} was served")
        frame = pd.DataFrame({"aun": ["101260303"], "school_year": [2024]})
        frame.to_parquet(refined / "lea.parquet", index=False)
        monkeypatch.setenv("PDE_REFINED_URL", f"http://127.0.0.1:{port}/refined")
        staged = resolve_refined()
        try:
            found = pd.read_parquet(staged / "lea.parquet")
            assert found["aun"].tolist() == ["101260303"]
            assert not (staged / "index.json").exists()
        finally:
            for child in staged.iterdir():
                child.unlink()
            staged.rmdir()
    finally:
        server.shutdown()
        monkeypatch.delenv("PDE_REFINED_URL", raising=False)


def test_data_image_does_not_copy_the_data_directory() -> None:
    data_image = Path("Dockerfile.data").read_text()
    assert "COPY pa_edu" in data_image
    assert 'CMD ["python", "-m", "pa_edu.serve"]' in data_image
    assert "data/refined" not in data_image
    assert "data/raw" not in data_image
    assert "ARG PDE_GIT_SHA" in data_image
    assert os.environ.get("PDE_REFINED_URL", "") == ""


def _workbook(text: str) -> bytes:
    from io import BytesIO

    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet["A1"] = "AUN"
    sheet["A2"] = "101260303"
    sheet["B1"] = "note"
    sheet["B2"] = text
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def _large_workbook(minimum: int) -> bytes:
    from io import BytesIO

    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet["A1"] = "AUN"
    # Random cells compress poorly, so the file on disk is past the zip chunk.
    for index in range(400):
        sheet.cell(index + 2, 1, f"{index:09d}")
        sheet.cell(index + 2, 2, os.urandom(48).hex())
    buffer = BytesIO()
    book.save(buffer)
    blob = buffer.getvalue()
    if len(blob) <= minimum:
        raise AssertionError(f"workbook is {len(blob)} bytes, need more than {minimum}")
    return blob


def _data(tmp_path: Path) -> tuple[Path, Path]:
    refined = tmp_path / "refined"
    refined.mkdir()
    return tmp_path, refined


def _retain(
    data: Path,
    *,
    catalog_id: str,
    source_id: str,
    filename: str,
    content: bytes,
    school_year: int | None,
    source_url: str,
    page_url: str,
) -> dict:
    entry = CatalogEntry(
        id=catalog_id,
        source_id=source_id,
        source_url=source_url,
        page_url=page_url,
        parser="personnel" if source_id == "personnel" else "gfb",
        status="stable",
        school_year=school_year,
        filename=filename,
    )
    return store_bytes(entry, content, data, load_index(data), filename)


def _open_zip(port: int, table: str, query: str = "") -> tuple[object, zipfile.ZipFile]:
    response = urlopen(f"http://127.0.0.1:{port}/sources/{table}.zip{query}")
    body = response.read()
    return response, zipfile.ZipFile(io.BytesIO(body))


def _assert_404(url: str, sentinel: bytes) -> None:
    try:
        urlopen(url)
    except HTTPError as error:
        assert error.code == 404
        assert sentinel not in error.read()
    else:
        raise AssertionError(f"{url} was served")


def test_source_zip_matches_distinct_document_ids(tmp_path: Path) -> None:
    data, refined = _data(tmp_path)
    cited_early = _retain(
        data,
        catalog_id="gfb-2023",
        source_id="gfb",
        filename="Report.xlsx",
        content=_workbook("budget 2023"),
        school_year=2023,
        source_url="https://www.pa.gov/files/Report.xlsx?q=<script>&x=1",
        page_url="https://www.pa.gov/agencies/education?y=2",
    )
    cited_late = _retain(
        data,
        catalog_id="gfb-2024",
        source_id="gfb",
        filename="Report.xlsx",
        content=_workbook("budget 2024"),
        school_year=2024,
        source_url="https://www.pa.gov/files/Report-2024.xlsx",
        page_url="https://www.pa.gov/agencies/education",
    )
    uncited = _retain(
        data,
        catalog_id="gfb-2022",
        source_id="gfb",
        filename="Report.xlsx",
        content=_workbook("budget 2022"),
        school_year=2022,
        source_url="https://www.pa.gov/files/Report-2022.xlsx",
        page_url="https://www.pa.gov/agencies/education",
    )
    frame = pd.DataFrame({
        "aun": ["101260303", "101260303", "101000000"],
        "document_id": [
            cited_early["document_id"],
            cited_early["document_id"],
            cited_late["document_id"],
        ],
    })
    frame.to_parquet(refined / "gfb_expenditure.parquet", index=False)
    server, port = _server(refined)
    try:
        response, archive = _open_zip(port, "gfb_expenditure", "?path=../raw/index.json")
        assert response.status == 200
        assert response.headers["Content-Disposition"] == 'attachment; filename="gfb_expenditure-sources.zip"'
        names = set(archive.namelist())
        assert names == {"gfb-2023--Report.xlsx", "gfb-2024--Report.xlsx"}
        assert Path(uncited["path"]).is_file()
        for record, entry in (
            (cited_early, "gfb-2023--Report.xlsx"),
            (cited_late, "gfb-2024--Report.xlsx"),
        ):
            payload = archive.read(entry)
            assert payload == Path(record["path"]).read_bytes()
            assert hashlib.sha256(payload).hexdigest() == record["sha256"]
            assert archive.getinfo(entry).compress_type == zipfile.ZIP_STORED
        head = urlopen(Request(f"http://127.0.0.1:{port}/sources/gfb_expenditure.zip", method="HEAD"))
        assert head.status == 200
        assert head.headers["Content-Disposition"] == 'attachment; filename="gfb_expenditure-sources.zip"'
        assert head.read() == b""
        documents = documents_for(refined / "gfb_expenditure.parquet", data)
        assert [doc["document_id"] for doc in documents] == [
            cited_early["document_id"],
            cited_late["document_id"],
        ]
    finally:
        server.shutdown()


def test_personnel_and_document_zips_follow_their_rules(tmp_path: Path) -> None:
    data, refined = _data(tmp_path)
    _retain(
        data, catalog_id="personnel-2022", source_id="personnel", filename="Staff.xlsx",
        content=_workbook("staff 2022"), school_year=2022,
        source_url="https://www.pa.gov/files/staff-2022.xlsx",
        page_url="https://www.pa.gov/agencies/education/staff",
    )
    staff_2023 = _retain(
        data, catalog_id="personnel-2023", source_id="personnel", filename="Staff.xlsx",
        content=_workbook("staff 2023"), school_year=2023,
        source_url="https://www.pa.gov/files/staff-2023.xlsx",
        page_url="https://www.pa.gov/agencies/education/staff",
    )
    staff_2024 = _retain(
        data, catalog_id="personnel-2024", source_id="personnel", filename="Staff.xlsx",
        content=_workbook("staff 2024"), school_year=2024,
        source_url="https://www.pa.gov/files/staff-2024.xlsx",
        page_url="https://www.pa.gov/agencies/education/staff",
    )
    budget = _retain(
        data, catalog_id="gfb-2024", source_id="gfb", filename="Budget.xlsx",
        content=_workbook("budget"), school_year=2024,
        source_url="https://www.pa.gov/files/Budget.xlsx",
        page_url="https://www.pa.gov/agencies/education",
    )
    years = pd.DataFrame({"school_year": [2024, 2023, 2024], "source_file": ["Staff.xlsx"] * 3})
    years.to_parquet(refined / "professional_assignment.parquet", index=False)
    years.to_parquet(refined / "professional_staff.parquet", index=False)
    listed = [staff_2024["document_id"], budget["document_id"]]
    pd.DataFrame({
        "document_id": [*listed, "personnel-2022-not-in-index"],
        "catalog_id": ["personnel-2024", "gfb-2024", "missing"],
    }).to_parquet(refined / "document.parquet", index=False)
    server, port = _server(refined)
    try:
        for table in ("professional_assignment", "professional_staff"):
            _response, archive = _open_zip(port, table)
            assert set(archive.namelist()) == {
                "personnel-2023--Staff.xlsx",
                "personnel-2024--Staff.xlsx",
            }
            assert hashlib.sha256(archive.read("personnel-2023--Staff.xlsx")).hexdigest() == staff_2023["sha256"]
            assert hashlib.sha256(archive.read("personnel-2024--Staff.xlsx")).hexdigest() == staff_2024["sha256"]
        _response, archive = _open_zip(port, "document")
        assert set(archive.namelist()) == {
            "gfb-2024--Budget.xlsx",
            "personnel-2024--Staff.xlsx",
        }
        assert hashlib.sha256(archive.read("gfb-2024--Budget.xlsx")).hexdigest() == budget["sha256"]
    finally:
        server.shutdown()


def test_derived_tables_and_all_null_document_ids_are_404(tmp_path: Path) -> None:
    _data_dir, refined = _data(tmp_path)
    tables = {
        "school": {"aun": ["101260303"], "school_number": ["9999"], "school_name": ["Alpha"]},
        "grade": {"grade_code": ["001"], "label": ["Grade 1"], "band": ["elementary"], "session": ["full"]},
        "account": {"function_code": ["1000"], "object_code": ["100"], "function_name": ["Instruction"]},
        "revenue_account": {"account_code": ["6111"], "name": ["Current real estate"]},
        "chart_description": {"kind": ["function"], "code": ["1000"], "name": ["Instruction"], "description": ["text"]},
    }
    for name, columns in tables.items():
        pd.DataFrame(columns).to_parquet(refined / f"{name}.parquet", index=False)
    pd.DataFrame({"aun": ["101260303"], "document_id": [None]}).to_parquet(
        refined / "lea.parquet", index=False
    )
    server, port = _server(refined)
    try:
        for name in (*tables, "lea"):
            _assert_404(f"http://127.0.0.1:{port}/sources/{name}.zip", b"PK")
    finally:
        server.shutdown()


def test_derived_zips_are_the_union_of_their_feeders(tmp_path: Path) -> None:
    data, refined = _data(tmp_path)
    enrollment = _retain(
        data, catalog_id="enrollment-2024", source_id="enrollment", filename="Enrollment.xlsx",
        content=_workbook("enroll"), school_year=2024,
        source_url="https://www.pa.gov/files/Enrollment.xlsx",
        page_url="https://www.pa.gov/agencies/education",
    )
    uncited = _retain(
        data, catalog_id="enrollment-2022", source_id="enrollment", filename="Old.xlsx",
        content=_workbook("not cited"), school_year=2022,
        source_url="https://www.pa.gov/files/Old-enrollment.xlsx",
        page_url="https://www.pa.gov/agencies/education",
    )
    gfb_exp = _retain(
        data, catalog_id="gfb-exp-2024", source_id="gfb", filename="Budget.xlsx",
        content=_workbook("budget expense"), school_year=2024,
        source_url="https://www.pa.gov/files/Budget.xlsx",
        page_url="https://www.pa.gov/agencies/education",
    )
    gfb_rev = _retain(
        data, catalog_id="gfb-rev-2024", source_id="gfb", filename="Revenue.xlsx",
        content=_workbook("budget revenue"), school_year=2024,
        source_url="https://www.pa.gov/files/Revenue-budget.xlsx",
        page_url="https://www.pa.gov/agencies/education",
    )
    afr_exp = _retain(
        data, catalog_id="afr-exp-2024", source_id="afr", filename="Actual.xlsx",
        content=_workbook("actual expense"), school_year=2024,
        source_url="https://www.pa.gov/files/Actual.xlsx",
        page_url="https://www.pa.gov/agencies/education",
    )
    afr_rev = _retain(
        data, catalog_id="afr-rev-2024", source_id="afr", filename="Revenue.xlsx",
        content=_workbook("actual revenue"), school_year=2024,
        source_url="https://www.pa.gov/files/Actual-revenue.xlsx",
        page_url="https://www.pa.gov/agencies/education",
    )
    chart = _retain(
        data, catalog_id="chart-2024", source_id="chart", filename="Chart.pdf",
        content=_workbook("chart"), school_year=2024,
        source_url="https://www.pa.gov/files/Chart.pdf",
        page_url="https://www.pa.gov/agencies/education",
    )
    chart_old = _retain(
        data, catalog_id="chart-2020", source_id="chart", filename="Chart-old.pdf",
        content=_workbook("chart-old-bytes"), school_year=2020,
        source_url="https://www.pa.gov/files/Chart-old.pdf",
        page_url="https://www.pa.gov/agencies/education",
    )
    decoy = _retain(
        data, catalog_id="charting-2024", source_id="charting", filename="Charting.xlsx",
        content=_workbook("charting-decoy"), school_year=2024,
        source_url="https://www.pa.gov/files/Charting.xlsx",
        page_url="https://www.pa.gov/agencies/education",
    )
    secret = data / "secret.bin"
    secret.write_bytes(b"SECRET-BYTES-NOT-IN-ZIP")
    index = load_index(data)
    index["documents"][chart_old["document_id"]]["path"] = str(secret)
    save_index(data, index)
    extra = Path(chart["path"]).parent / "not-indexed.bin"
    extra.write_bytes(b"EXTRA-RAW-BYTES")
    pd.DataFrame({
        "document_id": [enrollment["document_id"], "enrollment-not-in-index"],
    }).to_parquet(refined / "enrollment.parquet", index=False)
    pd.DataFrame({"document_id": [gfb_exp["document_id"]]}).to_parquet(
        refined / "gfb_expenditure.parquet", index=False
    )
    pd.DataFrame({
        "document_id": [afr_exp["document_id"], gfb_exp["document_id"]],
    }).to_parquet(refined / "afr_expenditure.parquet", index=False)
    pd.DataFrame({"document_id": [afr_exp["document_id"]]}).to_parquet(
        refined / "afr_expenditure_school.parquet", index=False
    )
    pd.DataFrame({"document_id": [afr_rev["document_id"]]}).to_parquet(
        refined / "afr_revenue.parquet", index=False
    )
    pd.DataFrame({"document_id": [gfb_rev["document_id"]]}).to_parquet(
        refined / "gfb_revenue.parquet", index=False
    )
    for name in ("school", "account", "revenue_account", "chart_description", "grade"):
        pd.DataFrame({"note": ["derived"]}).to_parquet(refined / f"{name}.parquet", index=False)
    assert DERIVED_FEEDERS == {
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
    feeders = {
        "school": (("enrollment",), ()),
        "account": (
            ("gfb_expenditure", "afr_expenditure", "afr_expenditure_school"),
            ("chart",),
        ),
        "revenue_account": (("afr_revenue", "gfb_revenue"), ("chart",)),
        "chart_description": ((), ("chart",)),
    }
    expected = {
        "school": {"enrollment-2024"},
        "account": {"afr-exp-2024", "gfb-exp-2024", "chart-2024", "chart-2020"},
        "revenue_account": {"afr-rev-2024", "gfb-rev-2024", "chart-2024", "chart-2020"},
        "chart_description": {"chart-2024", "chart-2020"},
    }
    server, port = _server(refined)
    try:
        for table, (feeder_tables, source_ids) in feeders.items():
            documents = documents_for(refined / f"{table}.parquet", data)
            assert {doc["document_id"] for doc in documents} == _feeder_ids(
                data, refined, feeder_tables, source_ids
            )
            assert {doc["catalog_id"] for doc in documents} == expected[table]
            assert uncited["document_id"] not in {doc["document_id"] for doc in documents}
            assert decoy["document_id"] not in {doc["document_id"] for doc in documents}
            _response, archive = _open_zip(port, table, "?path=../raw/index.json")
            present = [doc["entry_name"] for doc in documents if doc["path"] is not None]
            missing = [doc for doc in documents if doc["path"] is None]
            assert archive.namelist() == present + (["MISSING.txt"] if missing else [])
            for doc in documents:
                if doc["path"] is None:
                    continue
                payload = archive.read(doc["entry_name"])
                assert payload == Path(doc["path"]).read_bytes()
                assert hashlib.sha256(payload).hexdigest() == doc["sha256"]
                assert archive.getinfo(doc["entry_name"]).compress_type == zipfile.ZIP_STORED
            note = archive.read("MISSING.txt").decode() if missing else ""
            for doc in missing:
                assert f"{doc['entry_name']}\t{doc['sha256']}" in note
            raw = b"".join(archive.read(name) for name in archive.namelist())
            assert b"SECRET-BYTES-NOT-IN-ZIP" not in raw
            assert b"EXTRA-RAW-BYTES" not in raw
            assert b"charting-decoy" not in raw
            assert b"chart-old-bytes" not in raw
            assert b"not cited" not in raw
        _response, account = _open_zip(port, "account")
        assert account.namelist() == [
            "afr-exp-2024--Actual.xlsx",
            "chart-2024--Chart.pdf",
            "gfb-exp-2024--Budget.xlsx",
            "MISSING.txt",
        ]
        assert account.read("MISSING.txt").decode().startswith("chart-2020--Chart-old.pdf\t")
        _assert_404(f"http://127.0.0.1:{port}/sources/grade.zip", b"SECRET-BYTES-NOT-IN-ZIP")
        _assert_404(f"http://127.0.0.1:{port}/sources/grade.zip?path=../raw/index.json", b"PK")
    finally:
        server.shutdown()


def _feeder_ids(
    data: Path,
    refined: Path,
    tables: tuple[str, ...],
    source_ids: tuple[str, ...],
) -> set[str]:
    """Document ids of the feeder tables, plus every index row with that source id."""
    found: set[str] = set()
    for table in tables:
        for doc in documents_for(refined / f"{table}.parquet", data):
            found.add(doc["document_id"])
    if source_ids:
        for record in load_index(data)["documents"].values():
            if record.get("source_id") in source_ids:
                found.add(record["document_id"])
    return found


def test_a_missing_retained_file_is_listed_in_the_zip(tmp_path: Path) -> None:
    data, refined = _data(tmp_path)
    present = _retain(
        data, catalog_id="gfb-2024", source_id="gfb", filename="Budget.xlsx",
        content=_workbook("kept"), school_year=2024,
        source_url="https://www.pa.gov/files/Budget.xlsx",
        page_url="https://www.pa.gov/agencies/education",
    )
    missing = _retain(
        data, catalog_id="gfb-2023", source_id="gfb", filename="Old.xlsx",
        content=_workbook("gone"), school_year=2023,
        source_url="https://www.pa.gov/files/Old.xlsx",
        page_url="https://www.pa.gov/agencies/education",
    )
    outside = tmp_path / "secret.bin"
    outside.write_bytes(b"SECRET-BYTES-NOT-IN-ZIP")
    escaped = _retain(
        data, catalog_id="gfb-2021", source_id="gfb", filename="Escape.xlsx",
        content=_workbook("escape"), school_year=2021,
        source_url="https://www.pa.gov/files/Escape.xlsx",
        page_url="https://www.pa.gov/agencies/education",
    )
    index = load_index(data)
    index["documents"][escaped["document_id"]]["path"] = str(outside)
    save_index(data, index)
    Path(missing["path"]).unlink()
    pd.DataFrame({
        "document_id": [present["document_id"], missing["document_id"], escaped["document_id"]],
    }).to_parquet(refined / "gfb_expenditure.parquet", index=False)
    server, port = _server(refined)
    try:
        response, archive = _open_zip(port, "gfb_expenditure")
        assert response.status == 200
        assert set(archive.namelist()) == {"gfb-2024--Budget.xlsx", "MISSING.txt"}
        assert hashlib.sha256(archive.read("gfb-2024--Budget.xlsx")).hexdigest() == present["sha256"]
        note = archive.read("MISSING.txt").decode()
        assert "gfb-2023--Old.xlsx" in note
        assert missing["sha256"] in note
        assert "gfb-2021--Escape.xlsx" in note
        assert escaped["sha256"] in note
        raw = b"".join(archive.read(name) for name in archive.namelist())
        assert b"SECRET-BYTES-NOT-IN-ZIP" not in raw
        assert _workbook("gone") not in raw
    finally:
        server.shutdown()


def test_source_paths_cannot_escape_the_table_name(tmp_path: Path) -> None:
    data, refined = _data(tmp_path)
    sentinel = b"WORKBOOK-SENTINEL"
    (data / "raw").mkdir()
    (data / "raw" / "index.json").write_bytes(sentinel)
    (data / "raw.zip").write_bytes(sentinel)
    extract = data / "extract"
    extract.mkdir()
    (extract / "sheet.parquet").write_bytes(sentinel)
    download = data / "download"
    download.mkdir()
    (download / "pde.duckdb").write_bytes(sentinel)
    (data / "status").mkdir()
    (data / "status" / "runs.json").write_bytes(sentinel)
    pd.DataFrame({"aun": ["101260303"]}).to_parquet(refined / "lea.parquet", index=False)
    server, port = _server(refined)
    base = f"http://127.0.0.1:{port}"
    try:
        for path in (
            "/sources/../raw/index.json",
            "/sources/%2e%2e%2fraw.zip",
            "/sources/%2E%2E%2Fraw.zip",
            "/sources/..%2fraw.zip",
            "/sources/%2e%2e/%2e%2e/raw/index.json",
            "/sources/lea.parquet.zip",
            "/sources/a/b.zip",
            "/sources/not_a_table.zip",
            "/raw/index.json",
            "/raw/../raw/index.json",
            "/extract/sheet.parquet",
            "/status/runs.json",
            "/download/pde.duckdb",
        ):
            _assert_404(f"{base}{path}", sentinel)
    finally:
        server.shutdown()


def test_source_zip_is_chunked_rather_than_buffered(tmp_path: Path) -> None:
    data, refined = _data(tmp_path)
    content = _large_workbook(CHUNK)
    record = _retain(
        data, catalog_id="enrollment-2024", source_id="enrollment", filename="Enrollment.xlsx",
        content=content, school_year=2024,
        source_url="https://www.pa.gov/files/Enrollment.xlsx",
        page_url="https://www.pa.gov/agencies/education",
    )
    assert Path(record["path"]).stat().st_size > CHUNK
    pd.DataFrame({"document_id": [record["document_id"]]}).to_parquet(
        refined / "enrollment.parquet", index=False
    )
    server, port = _server(refined)
    try:
        response = urlopen(f"http://127.0.0.1:{port}/sources/enrollment.zip")
        assert response.status == 200
        assert response.headers["Content-Disposition"] == 'attachment; filename="enrollment-sources.zip"'
        # The archive is written as it is read. A buffered zip would know its length.
        assert response.headers.get("Content-Length") is None or response.headers.get("Transfer-Encoding") == "chunked"
        archive = zipfile.ZipFile(io.BytesIO(response.read()))
        assert archive.namelist() == ["enrollment-2024--Enrollment.xlsx"]
        assert hashlib.sha256(archive.read("enrollment-2024--Enrollment.xlsx")).hexdigest() == record["sha256"]
    finally:
        server.shutdown()


def _error_body(url: str) -> tuple[int, bytes]:
    try:
        urlopen(url)
    except HTTPError as error:
        return error.code, error.read()
    else:
        raise AssertionError(f"{url} was served")


def test_overlong_source_table_names_are_404(tmp_path: Path) -> None:
    _data_dir, refined = _data(tmp_path)
    pd.DataFrame({"aun": ["101260303"]}).to_parquet(refined / "lea.parquet", index=False)
    server, port = _server(refined)
    base = f"http://127.0.0.1:{port}"
    try:
        code, unknown = _error_body(f"{base}/sources/not_a_table.zip")
        assert code == 404
        assert unknown
        for length in (300, 4000):
            name = "a" * length
            long_code, body = _error_body(f"{base}/sources/{name}.zip")
            assert long_code == 404
            assert body == unknown
    finally:
        server.shutdown()


def test_nul_in_index_path_is_listed_missing(tmp_path: Path) -> None:
    data, refined = _data(tmp_path)
    present = _retain(
        data, catalog_id="gfb-2024", source_id="gfb", filename="Budget.xlsx",
        content=_workbook("kept"), school_year=2024,
        source_url="https://www.pa.gov/files/Budget.xlsx",
        page_url="https://www.pa.gov/agencies/education",
    )
    broken = _retain(
        data, catalog_id="gfb-2023", source_id="gfb", filename="Old.xlsx",
        content=_workbook("nul"), school_year=2023,
        source_url="https://www.pa.gov/files/Old.xlsx",
        page_url="https://www.pa.gov/agencies/education",
    )
    index = load_index(data)
    index["documents"][broken["document_id"]]["path"] = str(data / "raw" / "gfb" / "bad\x00name.xlsx")
    save_index(data, index)
    pd.DataFrame({
        "document_id": [present["document_id"], broken["document_id"]],
    }).to_parquet(refined / "gfb_expenditure.parquet", index=False)
    server, port = _server(refined)
    try:
        response, archive = _open_zip(port, "gfb_expenditure")
        assert response.status == 200
        assert "gfb-2024--Budget.xlsx" in archive.namelist()
        assert hashlib.sha256(archive.read("gfb-2024--Budget.xlsx")).hexdigest() == present["sha256"]
        note = archive.read("MISSING.txt").decode()
        assert "gfb-2023--Old.xlsx" in note
        assert broken["sha256"] in note
        raw = b"".join(archive.read(name) for name in archive.namelist())
        assert _workbook("nul") not in raw
    finally:
        server.shutdown()
