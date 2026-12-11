# Acquisition

`sources/catalog.toml` is the list of files the rebuild may fetch. One `[[document]]` is one file.

| Field | Meaning |
| --- | --- |
| `id` | Stable catalog id. Unique. |
| `source_id` | Family, and the first directory under `data/raw/` |
| `source_url` | Bytes to fetch |
| `page_url` | PDE page the file was found on |
| `parser` | Name in `pa_edu.refine.PARSERS` |
| `status` | `stable` or `review` |
| `school_year` | Four-digit start year (`2024` is 2024–25). Omitted on a multi-year file. Taken from this field, not from a header string |
| `fetch` | `http`, or `edna` for the directory form |
| `filename` | Saved name, when the URL does not carry one |

`pa.gov` returns 403 without the User-Agent in `pa_edu.common.HEADERS`. Every fetch uses that header.

## stable and review

`stable` is downloaded if needed, extracted, and parsed into facts.

`review` is downloaded and, when it is a workbook, extracted. It is not parsed. A new or moved header stays `review` until a parser rule and a check exist.

A parser raises on an unknown layout, `check` reports an error, a catalog entry has to be left in `review`, or a refresh run fails on data it cannot interpret. Open one GitHub issue per distinct cause. Put the catalog id or check message, the file or document id, the exact error text, and the PDE source URL in the body. Keep the entry in `review` (or the failing check red) until the issue's handling code lands. Reference the issue number in a comment next to the `review` entry in `sources/catalog.toml`. Closing the issue requires either a parser rule plus a `sources/checks.toml` cell and test, or an explicit decision recorded in the issue to leave the file in `review`.

## Raw cache

`python -m pa_edu.refine` walks the catalog. For each id, `materialize` returns the file already stored for that id when the bytes are still on disk. A missing file is fetched and saved at:

```text
data/raw/<source_id>/<sha256>/<filename>
```

The hash is the SHA-256 of the bytes. The same URL with new bytes is a new directory. The previous hash stays. `document_id` is `<catalog id>-<first 12 hex of the sha256>`.

The data service streams those retained files for one table at `/sources/<table>.zip`. Membership is the table's own documents in this index (`professional_assignment` and `professional_staff` use the `personnel` documents for the years in the table). `school`, `account`, `revenue_account`, and `chart_description` have no `document_id`; their zip is the feeder files named in `pa_edu/sources.py`. `refine.py` builds `school` from `enrollment`, `account` from the expenditure tables and the chart, `revenue_account` from the revenue tables and the chart, and `chart_description` from the chart. `grade` is `GRADE_LABELS` and has no zip. Nothing else under `data/raw` is served.

## Sheet extract

A workbook (`.xls`, `.xlsx`, `.xlsm`) is written to `data/extract/<document_id>/`, one parquet file per sheet, plus `meta.json`. `refine` and `personnel` read that extract. When the stored hash and the extract code still match, the extract is kept and Excel is not opened.

`python -m pa_edu.check` still opens the workbook. Its cell checks re-read the listed cells in `sources/checks.toml` from the file, and compare them to the parquet.

## A second run

When the catalog ids, the hashes, the parser code, and the parquet files match the stamp in `data/refined/_inputs.json`, `refine` prints `kept refined tables` and does not parse again. It still rebuilds `data/pde.duckdb` from `sql/model.sql` and then `sql/portal.sql`, and rebuilds `data/download/pde.duckdb` when `PDE_PARQUET_URL` is set.

`personnel` does the same with `data/refined/_personnel.json`. A match prints `kept personnel tables`.

## Discover

`python -m pa_edu.discover` prints links ending in `.xls`, `.xlsx`, or `.pdf` on the pages in `pa_edu.discover.PAGES` that are not already a catalog `source_url`.

On a full catalog run, `refine` also downloads workbook links from those pages that are not in the inventory. They are stored as `status = review` under `source_id` `discovered`, extracted, and left out of the fact tables until a catalog entry names a parser.

## LEA names

The EdNA directory extract (`parser = "edna"`, `fetch = "edna"`) is the LEA source. It writes `lea`: one row per AUN, with the directory name, category, status, and county. `in_directory` is true on those rows.

An AUN missing from that extract is added to `lea` only from six frames: `lea_year`, `enrollment`, `assessment_result`, `enrollment_iep`, `enrollment_low_income`, and `cohort_graduation`. The newest `school_year` is chosen first, so a later enrollment year beats an older finance row. Within one year the order is finance, then enrollment, then assessment, then IEP, then low income, then cohort graduation. The added row has `in_directory` false and `status` unknown. An AUN that appears only on another table, such as `charter_adm` or `real_estate_tax`, is not added.

The name printed on a finance or enrollment file stays on that file's rows. Finance names for a year are `lea_year` (`lea_name`, `county`, `inst_cat`, and the `document_id` of the file). Where a fact table has `lea_name`, that value is the name on that file, not a copy of the EdNA name.

Professional staff is a separate command, `python -m pa_edu.personnel`. It uses the same raw-cache and extract rules, with `source_id` `personnel`. The staff grain is in [schema.md](schema.md).
