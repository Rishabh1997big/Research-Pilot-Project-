# Report downloads (H1 to H5)

A finished report can be downloaded as **PDF**, **Word (.docx)** or **Markdown**: three buttons under the report's title
in the web app (`/app?run=<id>`).

## How it works

- `GET /api/research/{run_id}/report/download?format=pdf|docx|md` (default `pdf`). The file is made from the saved report
  JSON (the frozen contract) at the moment of the download; nothing is stored and the report is never changed.
- File name: the title as plain lower-case words, then the report's date, e.g.
  `japans-4-day-work-week-experiments-2026-11-29.pdf`.
- Owner-only (H4): the route sits with the other research routes, so with `ACCOUNTS_REQUIRED=true` only the report's
  owner can download it. Signed out gives 401; someone else's report gives the same 404 as a missing one.
- Errors are plain: an unknown format is 422 `E_INVALID_INPUT`, a report still being written is 409, a file that cannot be
  made is 500 `E_EXPORT_FAILED` (logged, never shown raw).

## What is in every file

Title, the date and number of sources, every section in order with its `[n]` citations exactly as written (empty
sections keep their fixed sentence, in grey italics), then the numbered source list with a clickable link for every web
address. Word and PDF have page numbers.

## Code

| File | What |
| --- | --- |
| `app/export/common.py` | The report reduced to plain parts, the file name, the formats |
| `app/export/markdown.py` | H3 Markdown (HTML in the text is neutralised, link text escaped) |
| `app/export/word.py` | H2 Word, with python-docx |
| `app/export/pdf.py` | H1 PDF, with fpdf2 and the bundled DejaVu Sans font (`app/export/fonts`, free licence included). A character the font lacks (for example Japanese) prints as "?" |
| `tests/test_export.py` | Every sample report in every format, read back and checked; the route; owner-only |

## H5: the analysis

When the report has a saved analysis that is still fresh (its `report_hash` matches the report's sections), every format
adds an "Analysis" part before the sources: the overall sentiment (with a line per section), then takeaways,
opportunities, risks and next steps, each with its `[n]` sources and the titles of the sections it comes from
(`app/agents/analysis/export.py`). Without an analysis, or with a stale one, the files are exactly as before. A problem
reading the analysis never stops a download; the analysis is then left out (logged).
