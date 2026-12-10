"""The post-deploy smoke test, against a service built from fixtures."""

from pathlib import Path

import pytest
from test_database import _data, _serve

from pa_edu.database import PARQUET_URL_ENV, write_databases
from pa_edu.smoke import smoke


def test_smoke_passes_on_a_built_service_and_fails_without_the_download(tmp_path: Path, monkeypatch) -> None:
    data, refined = _data(tmp_path)
    server, port = _serve(refined)
    base = f"http://127.0.0.1:{port}/refined"
    monkeypatch.setenv(PARQUET_URL_ENV, base)
    try:
        with pytest.raises(Exception) as missing:
            smoke(base)
        assert getattr(missing.value, "code", None) == 404
        write_databases(data, refined)
        assert smoke(base) == []
        (refined / "lea.parquet").unlink()
        problems = smoke(base)
        assert any("tables not served" in problem and "lea.parquet" in problem for problem in problems)
    finally:
        server.shutdown()
