"""Serve refined Parquet, a table browser, source workbooks, and a status page.

DuckDB ``httpfs`` reads ``/refined/<table>.parquet``. Range requests are
supported so a query can fetch the row groups it needs. Files are replaced
by rename, and names that are not a finished table are not served.

``/sources/<table>.zip`` streams the original workbooks that produced that
table. Membership is computed from the table and the raw index. Nothing else
under ``data/raw`` is served: ``/raw/...`` and ``/extract/...`` are 404.

``/pde.duckdb`` is the downloadable DuckDB file: views over this service's
parquet, written by ``refine`` when ``PDE_PARQUET_URL`` is set. It is 404
until a build has written it.

``/browse/<table>.parquet`` is one page of that file. ``/`` and ``/status``
are the check and inventory page. ``/status.json`` is the same report for a
monitor. Both read ``<data>/status/runs.json``.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import duckdb
import requests

from pa_edu.browse import render_browse
from pa_edu.common import DATA_DIR
from pa_edu.database import DATABASE_NAME, download_path
from pa_edu.sources import ZIP_PATH, documents_for, stream_zip
from pa_edu.status import render_status, status_report

TABLE_NAME = re.compile(r"[A-Za-z0-9_]+\.parquet")
PORT = int(os.environ.get("PDE_DATA_PORT", "8092"))


class Handler(BaseHTTPRequestHandler):
    root: Path = DATA_DIR / "refined"

    def do_GET(self) -> None:
        self._handle(send_body=True)

    def do_HEAD(self) -> None:
        self._handle(send_body=False)

    def log_message(self, fmt: str, *args) -> None:
        print(f"{self.address_string()} {fmt % args}")

    def _handle(self, send_body: bool) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path)
        if path in {"/", "/status", "/status.json"}:
            self._status(send_body, as_json=path == "/status.json")
            return
        if path == f"/{DATABASE_NAME}":
            file = download_path(self.root.parent)
            if not file.is_file():
                self.send_error(404)
                return
            self._send_file(file, send_body, name=DATABASE_NAME)
            return
        if path in {"/refined", "/refined/"}:
            self._list(send_body)
            return
        if path.startswith("/browse/"):
            name = path.removeprefix("/browse/")
            self._table(name, urllib.parse.parse_qs(parsed.query), send_body)
            return
        if path.startswith("/sources/"):
            self._sources(path, send_body)
            return
        name = path.removeprefix("/refined/")
        if name == path or not TABLE_NAME.fullmatch(name):
            self.send_error(404)
            return
        file = (self.root / name).resolve()
        if file.parent != self.root.resolve() or not file.is_file():
            self.send_error(404)
            return
        self._send_file(file, send_body)

    def _status(self, send_body: bool, *, as_json: bool) -> None:
        try:
            report = status_report(self.root.parent)
            if as_json:
                body = (json.dumps(report, indent=2) + "\n").encode()
                content_type = "application/json"
            else:
                body = render_status(report).encode()
                content_type = "text/html; charset=utf-8"
        except Exception:
            body = b"status unavailable\n"
            self._send_bytes(body, "text/plain; charset=utf-8", send_body, status=500)
            return
        self._send_bytes(body, content_type, send_body)

    def _send_bytes(self, body: bytes, content_type: str, send_body: bool, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if send_body:
            self.wfile.write(body)

    def _table(self, name: str, query: dict[str, list[str]], send_body: bool) -> None:
        if not TABLE_NAME.fullmatch(name):
            self.send_error(404)
            return
        file = (self.root / name).resolve()
        if file.parent != self.root.resolve() or not file.is_file():
            self.send_error(404)
            return
        body = render_browse(file, query).encode()
        self._send_bytes(body, "text/html; charset=utf-8", send_body)

    def _sources(self, path: str, send_body: bool) -> None:
        match = ZIP_PATH.fullmatch(path)
        if match is None:
            self.send_error(404)
            return
        table = match.group(1)
        root = self.root.resolve()
        try:
            file = (self.root / f"{table}.parquet").resolve()
            present = file.parent == root and file.is_file()
        except (OSError, ValueError):
            present = False
        if not present:
            self.send_error(404)
            return
        documents = documents_for(file, self.root.parent)
        if not documents:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", f'attachment; filename="{table}-sources.zip"')
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if send_body:
            stream_zip(self.wfile, documents)

    def _list(self, send_body: bool) -> None:
        if self.root.is_dir():
            names = sorted(path.name for path in self.root.glob("*.parquet") if TABLE_NAME.fullmatch(path.name))
        else:
            names = []
        body = (json.dumps({"tables": names}) + "\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if send_body:
            self.wfile.write(body)

    def _send_file(self, file: Path, send_body: bool, name: str | None = None) -> None:
        size = file.stat().st_size
        start, end, status = _range(self.headers.get("Range"), size)
        if status == 416:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.end_headers()
            return
        length = 0 if start is None else end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if name:
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if not send_body or start is None:
            return
        with file.open("rb") as handle:
            handle.seek(start)
            remaining = length
            while remaining:
                chunk = handle.read(min(remaining, 1024 * 1024))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)


def _range(header: str | None, size: int) -> tuple[int | None, int, int]:
    """Return start, end, and status. start is None when the body is empty."""
    if size == 0:
        if header:
            return None, 0, 416
        return None, 0, 200
    if not header:
        return 0, size - 1, 200
    if not header.startswith("bytes=") or "," in header:
        return None, 0, 416
    left, _, right = header.removeprefix("bytes=").partition("-")
    try:
        if left == "":
            if not right:
                return None, 0, 416
            length = int(right)
            if length <= 0:
                return None, 0, 416
            start = max(size - length, 0)
            end = size - 1
        else:
            start = int(left)
            end = int(right) if right else size - 1
    except ValueError:
        return None, 0, 416
    if start < 0 or start >= size or end < start:
        return None, 0, 416
    return start, min(end, size - 1), 206


def serve(host: str = "0.0.0.0", port: int = PORT, directory: Path | None = None) -> ThreadingHTTPServer:
    Handler.root = directory or (DATA_DIR / "refined")
    server = ThreadingHTTPServer((host, port), Handler)
    server.serve_forever()
    return server


def main() -> None:
    directory = DATA_DIR / "refined"
    print(f"serving {directory} on {PORT}")
    serve(port=PORT, directory=directory)


def resolve_refined() -> Path:
    """Local refined tables, or a copy read from the data service with httpfs.

    ``PDE_REFINED_URL`` is the service root, without a trailing slash, such as
    ``http://192.168.10.116:8092/refined``. Unset, this reads ``data/refined``.
    """
    url = os.environ.get("PDE_REFINED_URL", "").strip().rstrip("/")
    if not url:
        return DATA_DIR / "refined"
    response = requests.get(f"{url}/", timeout=120)
    response.raise_for_status()
    names = response.json()["tables"]
    stage = Path(tempfile.mkdtemp(prefix="pde-refined-"))
    connection = duckdb.connect()
    try:
        connection.execute("INSTALL httpfs; LOAD httpfs;")
        for name in names:
            if not isinstance(name, str) or "/" in name or not name.endswith(".parquet"):
                raise RuntimeError(f"refined listing has unexpected name {name!r}")
            temporary = stage / f".{name}.tmp"
            source = f"{url}/{name}"
            connection.execute(
                f"COPY (SELECT * FROM read_parquet({_sql_quote(source)})) "
                f"TO {_sql_quote(temporary.as_posix())} (FORMAT PARQUET)"
            )
            os.replace(temporary, stage / name)
    finally:
        connection.close()
    print(f"read {len(names)} refined tables from {url}")
    return stage


def _sql_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


if __name__ == "__main__":
    main()
