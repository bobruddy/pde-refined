"""The data page opens a table in the browser and still links the Parquet file."""

import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pandas as pd

from pa_edu.browse import _format_size, render_browse
from pa_edu.catalog import CatalogEntry
from pa_edu.serve import Handler
from pa_edu.sources import documents_for
from pa_edu.status import render_status, status_report
from pa_edu.storage import load_index, store_bytes


def _server(directory: Path) -> tuple[ThreadingHTTPServer, int]:
    Handler.root = directory
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_address[1]


def _rows(page: str) -> str:
    return page.split("<tbody>", 1)[1].split("</tbody>", 1)[0]


def test_status_table_name_opens_the_browser(tmp_path: Path) -> None:
    refined = tmp_path / "refined"
    refined.mkdir()
    pd.DataFrame({"aun": ["101260303"]}).to_parquet(refined / "lea.parquet", index=False)
    page = render_status(status_report(tmp_path))
    assert '<a href="/browse/lea.parquet">lea.parquet</a>' in page
    assert '<a href="/refined/lea.parquet">parquet</a>' in page


def test_pages_sort_and_filter(tmp_path: Path) -> None:
    path = tmp_path / "sample.parquet"
    frame = pd.DataFrame({
        "n": list(range(80)),
        "name": ["Alpha" if index % 2 == 0 else "beta" for index in range(80)],
    })
    frame.to_parquet(path, index=False)

    first = render_browse(path, {"sort": ["n"], "dir": ["asc"]})
    assert "Rows 1-50 of 80" in first
    assert "page 1 of 2" in first
    assert '<td class="num">0</td>' in _rows(first)
    assert '<td class="num">49</td>' in _rows(first)
    assert '<td class="num">50</td>' not in _rows(first)
    assert "Next" in first
    assert "Apply" not in first
    assert 'onchange="this.form.submit()"' in first
    assert 'dir=desc' in first
    assert '<span class="name">n</span>' in first
    assert 'aria-label="Sort by n">↑</a>' in first
    assert 'aria-label="Sort by name">↕</a>' in first
    assert 'aria-label="Filter n"' in first
    assert 'aria-label="Filter name"' in first
    for size in (50, 100, 150, 200, 250):
        assert f'value="{size}"' in first

    second = render_browse(path, {"page": ["2"], "sort": ["n"], "dir": ["asc"]})
    assert "Rows 51-80 of 80" in second
    assert "page 2 of 2" in second
    assert '<td class="num">50</td>' in _rows(second)
    assert '<td class="num">79</td>' in _rows(second)
    assert "Previous" in second
    assert "Next" not in second

    wide = render_browse(path, {"page_size": ["250"], "sort": ["n"], "dir": ["asc"]})
    assert "Rows 1-80 of 80" in wide
    assert _rows(wide).count("<tr>") == 80
    assert "Next" not in wide

    fallback = render_browse(path, {"page_size": ["1000"], "sort": ["n"], "dir": ["asc"]})
    assert "Rows 1-50 of 80" in fallback
    clamped = render_browse(path, {"page": ["99"], "sort": ["n"], "dir": ["asc"]})
    assert "page 2 of 2" in clamped

    filtered = render_browse(path, {"q.name": ["alpha"], "sort": ["n"], "dir": ["asc"]})
    assert "Rows 1-40 of 40" in filtered
    assert "beta" not in _rows(filtered)
    assert "q.name=alpha" in filtered
    assert 'aria-label="Filter name, contains alpha"' in filtered
    assert 'href="/refined/sample.parquet"' in filtered

    ignored = render_browse(path, {"q.missing": ["alpha"]})
    assert "Rows 1-50 of 80" in ignored
    opened = render_browse(path, {"open": ["name"]})
    assert 'name="q.name"' in opened
    assert 'aria-label="name contains"' in opened
    assert "Apply" in opened


def test_filter_is_a_literal_substring(tmp_path: Path) -> None:
    path = tmp_path / "sample.parquet"
    pd.DataFrame({
        "name": ["100% funded", "a_b", "axb", "Alpha"],
    }).to_parquet(path, index=False)

    percent = render_browse(path, {"q.name": ["%"]})
    assert "Rows 1-1 of 1" in percent
    assert "100% funded" in _rows(percent)
    assert "Alpha" not in _rows(percent)

    underscore = render_browse(path, {"q.name": ["_"]})
    assert "Rows 1-1 of 1" in underscore
    assert "a_b" in _rows(underscore)
    assert "axb" not in _rows(underscore)

    injected = render_browse(path, {"q.name": ["' OR 1=1 --"]})
    assert "No matching rows." in injected
    assert "Alpha" not in _rows(injected)


def test_nulls_stay_blank_and_text_stays_text(tmp_path: Path) -> None:
    path = tmp_path / "sample.parquet"
    frame = pd.DataFrame({
        "aun": ["101260303", "101000000"],
        "name": ["<script>", None],
        "amount": pd.Series([0, pd.NA], dtype="Int64"),
    })
    frame.to_parquet(path, index=False)
    page = render_browse(path, {"sort": ["aun"], "dir": ["asc"]})
    body = _rows(page)
    assert "<td>101260303</td>" in body
    assert "1.01260303" not in page
    assert "&lt;script&gt;" in body
    assert "<script>" not in page
    assert '<td class="num">0</td>' in body
    assert '<td class="num"></td>' in body
    assert "<td></td>" in body
    assert ">None<" not in body
    assert "NaN" not in body
    assert body.find(">101000000<") < body.find(">101260303<")


def test_sort_puts_nulls_last(tmp_path: Path) -> None:
    path = tmp_path / "sample.parquet"
    pd.DataFrame({"name": ["b", None, "a"]}).to_parquet(path, index=False)
    ascending = _rows(render_browse(path, {"sort": ["name"], "dir": ["asc"]}))
    assert ascending.find(">a<") < ascending.find(">b<") < ascending.find("<td></td>")
    descending = _rows(render_browse(path, {"sort": ["name"], "dir": ["desc"]}))
    assert descending.find(">b<") < descending.find(">a<") < descending.find("<td></td>")
    assert 'aria-label="Sort by name">↑</a>' in render_browse(path, {"sort": ["name"], "dir": ["asc"]})
    assert 'aria-label="Sort by name">↓</a>' in render_browse(path, {"sort": ["name"], "dir": ["desc"]})


def test_column_filters_are_anded(tmp_path: Path) -> None:
    path = tmp_path / "sample.parquet"
    pd.DataFrame({
        "name": ["Alpha", "Alpha", "beta"],
        "county": ["Allegheny", "Erie", "Allegheny"],
    }).to_parquet(path, index=False)

    both = render_browse(path, {"q.name": ["alpha"], "q.county": ["erie"]})
    assert "Rows 1-1 of 1" in both
    body = _rows(both)
    assert "Erie" in body
    assert "Allegheny" not in body
    assert "beta" not in body
    assert "q.name=alpha" in both
    assert "q.county=erie" in both

    opened = render_browse(path, {"q.name": ["alpha"], "q.county": ["erie"], "open": ["name"]})
    assert 'href="/browse/sample.parquet?q.county=erie"' in opened
    assert 'name="q.name"' in opened
    assert 'value="alpha"' in opened


def test_browse_route_serves_a_page_and_rejects_other_paths(tmp_path: Path) -> None:
    refined = tmp_path / "refined"
    refined.mkdir()
    payload = pd.DataFrame({"aun": ["101260303"], "name": ["Alpha"]})
    payload.to_parquet(refined / "lea.parquet", index=False)
    (refined / "broken.parquet").write_bytes(b"not parquet")
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "index.json").write_text("WORKBOOK-SENTINEL")
    server, port = _server(refined)
    try:
        home = urlopen(f"http://127.0.0.1:{port}/").read().decode()
        assert 'href="/browse/lea.parquet"' in home
        assert 'href="/refined/lea.parquet"' in home
        assert "WORKBOOK-SENTINEL" not in home
        page = urlopen(f"http://127.0.0.1:{port}/browse/lea.parquet")
        body = page.read().decode()
        assert page.status == 200
        assert "text/html" in page.headers["Content-Type"]
        assert page.headers["Cache-Control"] == "no-store"
        assert "Alpha" in body
        assert 'href="/refined/lea.parquet"' in body
        assert urlopen(f"http://127.0.0.1:{port}/refined/lea.parquet").read() == (refined / "lea.parquet").read_bytes()
        head = urlopen(Request(f"http://127.0.0.1:{port}/browse/lea.parquet", method="HEAD"))
        assert head.status == 200
        assert head.read() == b""
        broken = urlopen(f"http://127.0.0.1:{port}/browse/broken.parquet").read().decode()
        assert "could not be read" in broken
        assert "Traceback" not in broken
        assert str(tmp_path) not in broken
        assert 'href="/refined/broken.parquet"' in broken
        for path in (
            "/browse/../raw/index.json",
            "/browse/%2e%2e/raw/index.json",
            "/browse/.lea.parquet.tmp",
            "/browse/missing.parquet",
            "/browse/",
        ):
            try:
                urlopen(f"http://127.0.0.1:{port}{path}")
            except Exception as error:
                assert getattr(error, "code", None) == 404
            else:
                raise AssertionError(f"{path} was served")
    finally:
        server.shutdown()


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


def _retain(data: Path, **kwargs) -> dict:
    entry = CatalogEntry(
        id=kwargs["catalog_id"],
        source_id=kwargs["source_id"],
        source_url=kwargs["source_url"],
        page_url=kwargs["page_url"],
        parser="gfb",
        status="stable",
        school_year=kwargs.get("school_year"),
        filename=kwargs["filename"],
    )
    return store_bytes(entry, kwargs["content"], data, load_index(data), kwargs["filename"])


def _source_line(page: str) -> str:
    start = page.index('<p class="sources">')
    return page[start:page.index("</p>", start) + 4]


def test_source_section_matches_the_zip_membership(tmp_path: Path) -> None:
    refined = tmp_path / "refined"
    refined.mkdir()
    record = _retain(
        tmp_path,
        catalog_id="gfb-2024",
        source_id="gfb",
        filename="Budget<script>.xlsx",
        content=_workbook("budget"),
        school_year=2024,
        source_url="https://www.pa.gov/files/Budget.xlsx?q=<script>&x=1",
        page_url="https://www.pa.gov/agencies/education?y=2",
    )
    other = _retain(
        tmp_path,
        catalog_id="gfb-2023",
        source_id="gfb",
        filename="Other.xlsx",
        content=_workbook("other"),
        school_year=2023,
        source_url="https://www.pa.gov/files/Other.xlsx",
        page_url="https://www.pa.gov/agencies/education",
    )
    pd.DataFrame({
        "aun": ["101260303"],
        "document_id": [record["document_id"]],
    }).to_parquet(refined / "gfb_expenditure.parquet", index=False)
    documents = documents_for(refined / "gfb_expenditure.parquet", tmp_path)
    assert [doc["document_id"] for doc in documents] == [record["document_id"]]
    page = render_browse(refined / "gfb_expenditure.parquet")
    section = _source_line(page)
    total = sum(doc["size"] for doc in documents if doc["size"] is not None)
    assert section == (
        f'<p class="sources">Source workbooks: 1 file, {_format_size(total)}'
        ' — <a href="/sources/gfb_expenditure.zip">Download zip</a></p>'
    )
    assert "<table>" not in section
    assert "Catalog id" not in page
    assert "sha256" not in page
    assert record["sha256"] not in page
    assert "pa.gov" not in page
    assert "noopener" not in page
    assert "Download all workbooks" not in page
    assert "<script>" not in page
    assert str(tmp_path) not in page
    assert other["catalog_id"] not in page
    server, port = _server(refined)
    try:
        served = urlopen(f"http://127.0.0.1:{port}/browse/gfb_expenditure.parquet").read().decode()
        assert _source_line(served) == section
        head = urlopen(Request(f"http://127.0.0.1:{port}/browse/gfb_expenditure.parquet", method="HEAD"))
        assert head.status == 200
        assert head.read() == b""
    finally:
        server.shutdown()


def test_personnel_page_lists_years_from_the_same_membership(tmp_path: Path) -> None:
    refined = tmp_path / "refined"
    refined.mkdir()
    kept = _retain(
        tmp_path,
        catalog_id="personnel-2024",
        source_id="personnel",
        filename="Staff.xlsx",
        content=_workbook("staff"),
        school_year=2024,
        source_url="https://www.pa.gov/files/Staff.xlsx",
        page_url="https://www.pa.gov/agencies/education/staff",
    )
    _retain(
        tmp_path,
        catalog_id="personnel-2022",
        source_id="personnel",
        filename="Staff.xlsx",
        content=_workbook("old"),
        school_year=2022,
        source_url="https://www.pa.gov/files/Staff-2022.xlsx",
        page_url="https://www.pa.gov/agencies/education/staff",
    )
    pd.DataFrame({"school_year": [2024], "source_file": ["Staff.xlsx"]}).to_parquet(
        refined / "professional_assignment.parquet", index=False
    )
    documents = documents_for(refined / "professional_assignment.parquet", tmp_path)
    assert [doc["catalog_id"] for doc in documents] == ["personnel-2024"]
    page = render_browse(refined / "professional_assignment.parquet")
    section = _source_line(page)
    total = sum(doc["size"] for doc in documents if doc["size"] is not None)
    assert section == (
        f'<p class="sources">Source workbooks: 1 file, {_format_size(total)}'
        ' — <a href="/sources/professional_assignment.zip">Download zip</a></p>'
    )
    assert "personnel-2024" not in section
    assert kept["sha256"] not in page
    assert "personnel-2022" not in page
    assert "pa.gov" not in page
    assert "noopener" not in page


def test_derived_tables_say_there_is_no_source_workbook(tmp_path: Path) -> None:
    refined = tmp_path / "refined"
    refined.mkdir()
    tables = {
        "school": {"aun": ["101260303"], "school_number": ["9999"], "school_name": ["Alpha"]},
        "grade": {"grade_code": ["001"], "label": ["Grade 1"]},
        "account": {"function_code": ["1000"], "object_code": ["100"]},
        "revenue_account": {"account_code": ["6111"], "name": ["Current real estate"]},
        "chart_description": {"kind": ["function"], "code": ["1000"], "name": ["Instruction"]},
    }
    for name, columns in tables.items():
        path = refined / f"{name}.parquet"
        pd.DataFrame(columns).to_parquet(path, index=False)
        page = render_browse(path)
        section = _source_line(page)
        if name == "grade":
            assert section == "<p class=\"sources\">Built into the code; no source workbook.</p>"
        else:
            assert section == "<p class=\"sources\">Derived from other tables; no single source workbook.</p>"
        assert "Download zip" not in page
        assert "/sources/" not in page
        assert "<table>" not in section
    pd.DataFrame({"aun": ["101260303"], "document_id": [None]}).to_parquet(
        refined / "lea.parquet", index=False
    )
    blank = render_browse(refined / "lea.parquet")
    assert _source_line(blank) == (
        "<p class=\"sources\">Derived from other tables; no single source workbook.</p>"
    )
    assert "Download zip" not in blank
    server, port = _server(refined)
    try:
        try:
            urlopen(f"http://127.0.0.1:{port}/sources/school.zip")
        except HTTPError as error:
            assert error.code == 404
        else:
            raise AssertionError("school zip was served")
    finally:
        server.shutdown()


def test_a_missing_workbook_is_listed_without_a_size(tmp_path: Path) -> None:
    refined = tmp_path / "refined"
    refined.mkdir()
    record = _retain(
        tmp_path,
        catalog_id="gfb-2023",
        source_id="gfb",
        filename="Old.xlsx",
        content=_workbook("gone"),
        school_year=2023,
        source_url="https://www.pa.gov/files/Old.xlsx",
        page_url="https://www.pa.gov/agencies/education",
    )
    Path(record["path"]).unlink()
    pd.DataFrame({"document_id": [record["document_id"]]}).to_parquet(
        refined / "gfb_expenditure.parquet", index=False
    )
    documents = documents_for(refined / "gfb_expenditure.parquet", tmp_path)
    assert documents[0]["path"] is None
    assert documents[0]["sha256"] == record["sha256"]
    page = render_browse(refined / "gfb_expenditure.parquet")
    section = _source_line(page)
    assert section == (
        '<p class="sources">Source workbooks: 1 file, 0 B'
        ' — <a href="/sources/gfb_expenditure.zip">Download zip</a></p>'
    )
    assert "gfb-2023" not in section
    assert "Old.xlsx" not in section
    assert record["sha256"] not in page
    assert "pa.gov" not in page


def test_derived_page_links_the_feeder_zip_without_a_document_table(tmp_path: Path) -> None:
    refined = tmp_path / "refined"
    refined.mkdir()
    first = _retain(
        tmp_path,
        catalog_id="enrollment-2023",
        source_id="enrollment",
        filename="Enrollment.xlsx",
        content=_workbook("enroll 2023"),
        school_year=2023,
        source_url="https://www.pa.gov/files/Enrollment-2023.xlsx",
        page_url="https://www.pa.gov/agencies/education/enrollment",
    )
    second = _retain(
        tmp_path,
        catalog_id="enrollment-2024",
        source_id="enrollment",
        filename="Enrollment.xlsx",
        content=_workbook("enroll 2024"),
        school_year=2024,
        source_url="https://www.pa.gov/files/Enrollment-2024.xlsx",
        page_url="https://www.pa.gov/agencies/education/enrollment",
    )
    _retain(
        tmp_path,
        catalog_id="enrollment-2022",
        source_id="enrollment",
        filename="Old.xlsx",
        content=_workbook("not cited"),
        school_year=2022,
        source_url="https://www.pa.gov/files/Old-enrollment.xlsx",
        page_url="https://www.pa.gov/agencies/education/enrollment",
    )
    budget = _retain(
        tmp_path,
        catalog_id="gfb-2024",
        source_id="gfb",
        filename="Budget.xlsx",
        content=_workbook("budget"),
        school_year=2024,
        source_url="https://www.pa.gov/files/Budget.xlsx",
        page_url="https://www.pa.gov/agencies/education",
    )
    chart = _retain(
        tmp_path,
        catalog_id="chart-2024",
        source_id="chart",
        filename="Chart.pdf",
        content=_workbook("chart"),
        school_year=2024,
        source_url="https://www.pa.gov/files/Chart.pdf",
        page_url="https://www.pa.gov/agencies/education/chart",
    )
    pd.DataFrame({"document_id": [first["document_id"], second["document_id"], "missing-id"]}).to_parquet(
        refined / "enrollment.parquet", index=False
    )
    pd.DataFrame({"document_id": [budget["document_id"]]}).to_parquet(
        refined / "gfb_expenditure.parquet", index=False
    )
    pd.DataFrame({"aun": ["1"], "school_number": ["9999"], "school_name": ["Alpha"]}).to_parquet(
        refined / "school.parquet", index=False
    )
    pd.DataFrame({"function_code": ["1000"], "object_code": ["100"]}).to_parquet(
        refined / "account.parquet", index=False
    )
    pd.DataFrame({"kind": ["function"], "code": ["1000"]}).to_parquet(
        refined / "chart_description.parquet", index=False
    )
    pd.DataFrame({"account_code": ["6111"]}).to_parquet(
        refined / "revenue_account.parquet", index=False
    )
    pd.DataFrame({"grade_code": ["001"], "label": ["Grade 1"]}).to_parquet(
        refined / "grade.parquet", index=False
    )
    expected = {
        "school": [first["document_id"], second["document_id"]],
        "account": [chart["document_id"], budget["document_id"]],
        "chart_description": [chart["document_id"]],
        "revenue_account": [chart["document_id"]],
    }
    for name, ids in expected.items():
        documents = documents_for(refined / f"{name}.parquet", tmp_path)
        assert [doc["document_id"] for doc in documents] == ids
        page = render_browse(refined / f"{name}.parquet")
        section = _source_line(page)
        total = sum(doc["size"] for doc in documents if doc["size"] is not None)
        noun = "file" if len(documents) == 1 else "files"
        assert section == (
            f'<p class="sources">Source workbooks: {len(documents)} {noun}, {_format_size(total)}'
            f' — <a href="/sources/{name}.zip">Download zip</a></p>'
        )
        assert "<table>" not in section
        assert "Catalog id" not in page
        assert "PDE file" not in page
        assert "pa.gov" not in page
        assert "noopener" not in page
        assert chart["sha256"] not in page
    grade = render_browse(refined / "grade.parquet")
    assert _source_line(grade) == "<p class=\"sources\">Built into the code; no source workbook.</p>"
    assert "Download zip" not in grade
    assert "/sources/" not in grade
    server, port = _server(refined)
    try:
        served = urlopen(f"http://127.0.0.1:{port}/browse/account.parquet").read().decode()
        assert _source_line(served) == _source_line(render_browse(refined / "account.parquet"))
        try:
            urlopen(f"http://127.0.0.1:{port}/sources/grade.zip")
        except HTTPError as error:
            assert error.code == 404
        else:
            raise AssertionError("grade zip was served")
    finally:
        server.shutdown()
