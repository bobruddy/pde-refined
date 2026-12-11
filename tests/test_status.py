"""The data service status page reports runs and inventory, not file paths."""

import json
import threading
from html.parser import HTMLParser
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen

import pandas as pd
import pytest

from pa_edu import check, personnel, refine
from pa_edu.catalog import load_catalog
from pa_edu.common import ROOT
from pa_edu.serve import Handler
from pa_edu.status import catalog_posture, git_sha, record_run, render_status, status_report


def _server(directory: Path) -> tuple[ThreadingHTTPServer, int]:
    Handler.root = directory
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_address[1]


def test_runs_merge_and_drop_the_data_path(tmp_path: Path) -> None:
    record_run("refine", ok=True, documents=4, data_dir=tmp_path)
    record_run(
        "check",
        ok=False,
        errors=[f"missing {tmp_path}/raw/file.xlsx", "<script>alert(1)</script>"],
        data_dir=tmp_path,
    )
    stored = json.loads((tmp_path / "status" / "runs.json").read_text())
    assert stored["refine"]["documents"] == 4
    assert stored["check"]["ok"] is False
    assert stored["check"]["error_count"] == 2
    text = json.dumps(stored)
    assert str(tmp_path) not in text
    assert "<data>" in text

    report = status_report(tmp_path)
    assert report["ok"] is False
    assert report["runs_readable"] is True
    page = render_status(report)
    assert str(tmp_path) not in page
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;" in page
    assert "Checks failed · 2 errors" in page


def test_check_and_refine_failures_are_recorded(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("pa_edu.status.DATA_DIR", tmp_path)
    monkeypatch.setattr("pa_edu.check.run_checks", lambda data_dir=None: ["lea has a null aun"])
    with pytest.raises(SystemExit) as caught:
        check.main()
    assert caught.value.code == 1
    failed = json.loads((tmp_path / "status" / "runs.json").read_text())
    assert failed["check"]["errors"] == ["lea has a null aun"]

    monkeypatch.setattr("pa_edu.check.run_checks", lambda data_dir=None: [])
    check.main()
    passed = json.loads((tmp_path / "status" / "runs.json").read_text())
    assert passed["check"]["ok"] is True
    assert passed["check"]["error_count"] == 0

    def boom() -> None:
        raise RuntimeError(f"cannot read {tmp_path}/raw/book.xlsx")

    monkeypatch.setattr("pa_edu.refine.run", boom)
    with pytest.raises(RuntimeError):
        refine.main()
    text = (tmp_path / "status" / "runs.json").read_text()
    assert str(tmp_path) not in text
    recorded = json.loads(text)
    assert recorded["check"]["ok"] is True
    assert recorded["refine"]["ok"] is False
    assert "<data>" in recorded["refine"]["error"]

    def no_page(data_dir=None) -> None:
        raise RuntimeError(f"no page at {tmp_path}")

    monkeypatch.setattr("pa_edu.personnel.load_personnel", no_page)
    with pytest.raises(RuntimeError):
        personnel.main()
    personnel_text = (tmp_path / "status" / "runs.json").read_text()
    assert str(tmp_path) not in personnel_text
    assert json.loads(personnel_text)["personnel"]["ok"] is False


def test_inventory_uses_parquet_metadata_and_skips_junk(tmp_path: Path) -> None:
    refined = tmp_path / "refined"
    refined.mkdir()
    pd.DataFrame({"aun": ["101260303", "101000000"]}).to_parquet(refined / "lea.parquet", index=False)
    pd.DataFrame({
        "catalog_id": ["gfb-2024", "gfb-2020", "act1"],
        "source_id": ["gfb", "gfb", "act1"],
        "retrieved_at": [
            "2025-06-01T00:00:00+00:00",
            "2020-01-01T00:00:00+00:00",
            "2024-01-01T00:00:00+00:00",
        ],
        "school_year": [2024, 2020, None],
    }).to_parquet(refined / "document.parquet", index=False)
    (refined / ".lea.parquet.tmp").write_bytes(b"partial")
    (refined / "broken.parquet").write_bytes(b"not parquet")
    (refined / "_parts").mkdir()
    (refined / "_parts" / "shard.parquet").write_bytes(b"hidden")

    report = status_report(tmp_path)
    tables = {table["file"]: table for table in report["refined"]["tables"]}
    assert tables["lea.parquet"]["rows"] == 2
    assert tables["lea.parquet"]["bytes"] > 0
    assert "broken.parquet" in tables
    assert tables["broken.parquet"]["rows"] is None
    assert ".lea.parquet.tmp" not in tables
    assert "shard.parquet" not in tables
    assert report["refined"]["school_years"] == [2020, 2024]
    newest = report["refined"]["newest_document"]
    assert newest["catalog_id"] == "gfb-2024"
    assert newest["school_year"] == 2024
    page = render_status(report)
    assert "No refined tables." not in page
    assert "gfb-2024" in page
    assert "2020, 2024" in page
    assert "—" in page


def test_a_later_refine_failure_fails_the_page(tmp_path: Path) -> None:
    record_run("check", ok=True, errors=[], data_dir=tmp_path)
    record_run("refine", ok=False, error="duckdb locked", data_dir=tmp_path)
    report = status_report(tmp_path)
    assert report["ok"] is False
    assert report["check"]["ok"] is True
    page = render_status(report)
    assert "refine failed" in page
    assert "Checks passed" not in page


def test_unreadable_run_record_and_catalog_counts(tmp_path: Path) -> None:
    status = tmp_path / "status"
    status.mkdir()
    (status / "runs.json").write_text("{")
    report = status_report(tmp_path)
    assert report["ok"] is False
    assert report["runs_readable"] is False
    assert report["check"] is None
    page = render_status(report)
    assert "could not be read" in page

    entries = load_catalog(ROOT / "sources" / "catalog.toml")
    assert report["catalog"]["stable"] == sum(entry.status == "stable" for entry in entries)
    assert report["catalog"]["review"] == sum(entry.status == "review" for entry in entries)
    assert str(tmp_path) not in json.dumps(report)


def test_git_sha_must_look_like_a_commit(monkeypatch) -> None:
    monkeypatch.delenv("PDE_GIT_SHA", raising=False)
    assert git_sha() is None
    monkeypatch.setenv("PDE_GIT_SHA", "latest")
    assert git_sha() is None
    monkeypatch.setenv("PDE_GIT_SHA", "A" * 40)
    assert git_sha() == "a" * 40


def test_status_page_hides_raw_bytes(tmp_path: Path, monkeypatch) -> None:
    refined = tmp_path / "refined"
    refined.mkdir()
    pd.DataFrame({"aun": ["101260303"]}).to_parquet(refined / "lea.parquet", index=False)
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "index.json").write_text("WORKBOOK-SENTINEL")
    record_run("check", ok=True, errors=[], data_dir=tmp_path)
    monkeypatch.setenv("PDE_GIT_SHA", "abc1234")
    server, port = _server(refined)
    try:
        page = urlopen(f"http://127.0.0.1:{port}/")
        body = page.read().decode()
        assert page.status == 200
        assert "text/html" in page.headers["Content-Type"]
        assert page.headers["Cache-Control"] == "no-store"
        assert "Checks passed" in body
        assert "abc1234" in body
        assert "WORKBOOK-SENTINEL" not in body
        assert str(tmp_path) not in body
        same = urlopen(f"http://127.0.0.1:{port}/status").read().decode()
        assert "Checks passed" in same
        payload = json.loads(urlopen(f"http://127.0.0.1:{port}/status.json").read())
        assert payload["ok"] is True
        assert payload["git_sha"] == "abc1234"
        assert payload["refined"]["tables"][0]["file"] == "lea.parquet"
        assert payload["refined"]["tables"][0]["rows"] == 1
        assert "WORKBOOK-SENTINEL" not in json.dumps(payload)
        assert str(tmp_path) not in json.dumps(payload)
        head = urlopen(Request(f"http://127.0.0.1:{port}/status", method="HEAD"))
        assert head.status == 200
        assert head.read() == b""
        assert int(head.headers["Content-Length"]) > 0
    finally:
        server.shutdown()
        monkeypatch.delenv("PDE_GIT_SHA", raising=False)


def test_status_page_omits_the_workbook_note(tmp_path: Path) -> None:
    page = render_status(status_report(tmp_path))
    assert "not served here" not in page
    assert "raw extracts" not in page


def test_long_error_lists_are_truncated(tmp_path: Path) -> None:
    errors = [f"error {index} " + ("x" * 600) for index in range(45)]
    record_run("check", ok=False, errors=errors, data_dir=tmp_path)
    stored = json.loads((tmp_path / "status" / "runs.json").read_text())["check"]
    assert stored["error_count"] == 45
    assert len(stored["errors"]) == 40
    assert stored["errors_omitted"] == 5
    assert len(stored["errors"][0]) == 500
    assert stored["errors"][0].endswith("…")


class _Markup(HTMLParser):
    _VOID = {
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "source", "track", "wbr",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.stack: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in self._VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in self._VOID:
            return
        assert self.stack, tag
        assert self.stack[-1] == tag, (tag, self.stack)
        self.stack.pop()


def _assert_markup(page: str) -> None:
    parser = _Markup()
    parser.feed(page)
    parser.close()
    assert parser.stack == []


def _write_catalog(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "catalog.toml"
    path.write_text(body)
    return path


def _dialog(page: str, dialog_id: str) -> str:
    start = page.index(f'<dialog id="{dialog_id}">')
    end = page.index("</dialog>", start)
    return page[start:end]


def test_catalog_pages_are_labeled_deduped_and_sorted(tmp_path: Path) -> None:
    path = _write_catalog(tmp_path, """\
[[document]]
id = "same-a"
source_id = "same"
source_url = "https://example.test/same-a"
page_url = "https://example.test/same"
parser = "same"
status = "stable"
school_year = 2018

[[document]]
id = "same-b"
source_id = "same"
source_url = "https://example.test/same-b"
page_url = "https://example.test/same"
parser = "same"
status = "review"
school_year = 2018

[[document]]
id = "span-a"
source_id = "span"
source_url = "https://example.test/span-a"
page_url = "https://example.test/span"
parser = "span"
status = "stable"
school_year = 2019

[[document]]
id = "span-b"
source_id = "span"
source_url = "https://example.test/span-b"
page_url = "https://example.test/span"
parser = "span"
status = "stable"
school_year = 2016

[[document]]
id = "open-a"
source_id = "open"
source_url = "https://example.test/open-a"
page_url = "https://example.test/open"
parser = "open"
status = "stable"
school_year = 2020

[[document]]
id = "open-b"
source_id = "open"
source_url = "https://example.test/open-b"
page_url = "https://example.test/open"
parser = "open"
status = "review"

[[document]]
id = "order-z"
source_id = "order"
source_url = "https://example.test/z-file"
page_url = "https://example.test/z"
parser = "order"
status = "stable"
school_year = 2022

[[document]]
id = "order-a"
source_id = "order"
source_url = "https://example.test/a-file"
page_url = "https://example.test/a"
parser = "order"
status = "review"
school_year = 2021
""")
    report = status_report(tmp_path, catalog_path=path)
    assert report["catalog"].keys() == {"stable", "review", "sources"}
    sources = {row["source_id"]: row for row in report["catalog"]["sources"]}
    assert sources["same"].keys() == {"source_id", "stable", "review", "pages"}
    assert sources["same"]["stable"] == 1
    assert sources["same"]["review"] == 1
    assert sources["same"]["pages"] == [{"url": "https://example.test/same", "label": "2018"}]
    assert sources["span"]["pages"] == [{"url": "https://example.test/span", "label": "2016"}]
    assert sources["open"]["pages"] == [{
        "url": "https://example.test/open",
        "label": "https://example.test/open",
    }]
    assert sources["order"]["pages"] == [
        {"url": "https://example.test/a", "label": "2021"},
        {"url": "https://example.test/z", "label": "2022"},
    ]
    assert catalog_posture(path) == report["catalog"]

    page = render_status(report)
    assert (
        '<a href="https://example.test/same" target="_blank" rel="noopener noreferrer">same</a>'
        in page
    )
    assert '<button type="button" class="pages" data-pages="pages-order">order</button>' in page
    dialog = _dialog(page, "pages-order")
    assert dialog.count("<a ") == 2
    assert 'href="https://example.test/a"' in dialog
    assert 'href="https://example.test/z"' in dialog
    assert ">2021</a>" in dialog
    assert ">2022</a>" in dialog
    assert '<form method="dialog"><button type="submit">Close</button></form>' in page
    script = page.split("<script>", 1)[1].split("</script>", 1)[0]
    assert "showModal" in script
    assert "keydown" not in script
    assert "example.test" not in script
    _assert_markup(page)


def test_shared_page_sources_use_the_same_link(tmp_path: Path) -> None:
    path = _write_catalog(tmp_path, """\
[[document]]
id = "left"
source_id = "left"
source_url = "https://example.test/left-file"
page_url = "https://example.test/shared"
parser = "left"
status = "stable"
school_year = 2021

[[document]]
id = "right"
source_id = "right"
source_url = "https://example.test/right-file"
page_url = "https://example.test/shared"
parser = "right"
status = "review"
school_year = 2022
""")
    page = render_status(status_report(tmp_path, catalog_path=path))
    shared = '<a href="https://example.test/shared" target="_blank" rel="noopener noreferrer">'
    assert page.count(shared) == 2
    assert shared + "left</a>" in page
    assert shared + "right</a>" in page


def test_page_urls_and_labels_are_html_escaped(tmp_path: Path) -> None:
    nasty = 'https://example.test/q?x="<b>'
    path = _write_catalog(tmp_path, """\
[[document]]
id = "quote"
source_id = "quote"
source_url = "https://example.test/quote-file"
page_url = 'https://example.test/q?x="<b>'
parser = "quote"
status = "stable"
school_year = 2024

[[document]]
id = "marked-a"
source_id = "marked"
source_url = "https://example.test/marked-a"
page_url = 'https://example.test/q?x="<b>'
parser = "marked"
status = "stable"

[[document]]
id = "marked-b"
source_id = "marked"
source_url = "https://example.test/marked-b"
page_url = "https://example.test/plain"
parser = "marked"
status = "review"
school_year = 2020
""")
    report = status_report(tmp_path, catalog_path=path)
    sources = {row["source_id"]: row for row in report["catalog"]["sources"]}
    assert sources["quote"]["pages"] == [{"url": nasty, "label": "2024"}]
    assert sources["marked"]["pages"] == [
        {"url": "https://example.test/plain", "label": "2020"},
        {"url": nasty, "label": nasty},
    ]
    page = render_status(report)
    escaped = "https://example.test/q?x=&quot;&lt;b&gt;"
    assert f'<a href="{escaped}" target="_blank" rel="noopener noreferrer">quote</a>' in page
    dialog = _dialog(page, "pages-marked")
    assert f'<a href="{escaped}" target="_blank" rel="noopener noreferrer">{escaped}</a>' in dialog
    assert 'x="<b>' not in page
    _assert_markup(page)


def test_real_catalog_lists_saipe_pages_in_the_modal(tmp_path: Path) -> None:
    posture = catalog_posture(ROOT / "sources" / "catalog.toml")
    sources = {row["source_id"]: row for row in posture["sources"]}
    saipe = sources["saipe"]["pages"]
    assert len(saipe) == 21
    assert [page["label"] for page in saipe] == [str(year) for year in range(2004, 2025)]
    enrollment = sources["enrollment"]["pages"]
    assert len(enrollment) == 1
    assert len(sources["homeschool"]["pages"]) == 1
    assert len(sources["low_income"]["pages"]) == 1
    shared = enrollment[0]["url"]
    assert sources["homeschool"]["pages"][0]["url"] == shared
    assert sources["low_income"]["pages"][0]["url"] == shared
    assert enrollment[0]["label"] == shared
    assert len(sources["afr_reference"]["pages"]) == 1
    assert len(sources["chart"]["pages"]) == 1
    detailed = sources["afr_reference"]["pages"][0]["url"]
    assert sources["chart"]["pages"][0]["url"] == detailed

    refined = tmp_path / "refined"
    refined.mkdir()
    server, port = _server(refined)
    try:
        payload = json.loads(urlopen(f"http://127.0.0.1:{port}/status.json").read())
        page = urlopen(f"http://127.0.0.1:{port}/").read().decode()
    finally:
        server.shutdown()
    listed = {row["source_id"]: row for row in payload["catalog"]["sources"]}
    assert listed["saipe"]["pages"] == saipe
    assert {"source_id", "stable", "review", "pages"} <= set(listed["saipe"])
    assert payload["catalog"].keys() == {"stable", "review", "sources"}
    saved = tmp_path / "status.html"
    saved.write_text(page)
    body = saved.read_text()
    dialog = _dialog(body, "pages-saipe")
    assert dialog.count("<a ") == 21
    for item in saipe:
        assert f'href="{item["url"]}"' in dialog
        assert f'>{item["label"]}</a>' in dialog
    assert body.count(f'href="{shared}"') == 3
    assert body.count(f'href="{detailed}"') == 2
    assert '<form method="dialog"><button type="submit">Close</button></form>' in dialog
    assert "<script src" not in body
    assert "<img" not in body
    assert "<link" not in body
    assert "url(" not in body
    script = body.split("<script>", 1)[1].split("</script>", 1)[0]
    assert "census.gov" not in script
    assert "showModal" in script
    _assert_markup(body)
