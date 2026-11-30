"""H1 to H5: report downloads (PDF, Word, Markdown) and the download route.

Every file is read back (PDF with pypdf, Word with python-docx) and checked against the report: the title, every
section, every [n] citation has its numbered source, every web source is a working link. Offline: the sample reports in
contracts/samples and eval/fixtures/reports, a fake research runner, a temporary accounts database.
"""

from __future__ import annotations

import copy
import json
import re
import uuid
from io import BytesIO
from pathlib import Path

import pytest
from docx import Document as read_docx
from fastapi.testclient import TestClient
from pypdf import PdfReader

from app.agents.research import errors
from app.api import auth
from app.api import research as research_api
from app.api.main import app
from app.api.research import get_runner
from app.auth.store import AccountStore
from app.config import settings
from app.export import FORMATS, Section, export_report, filename_for, prepare

REPORT_FILES = sorted(Path("contracts/samples").glob("*.json")) + sorted(Path("eval/fixtures/reports").glob("*.json"))
CITATION = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")


PDF_TIMESTAMP = re.compile(rb"/CreationDate \(D:\d+Z?\)")
PDF_FILE_ID = re.compile(rb"/ID \[<[0-9A-Fa-f]+><[0-9A-Fa-f]+>\]")


def without_timestamp(content: bytes) -> bytes:
    """A PDF records the second it was made (and a file id hashed from it), so two PDFs of the same report differ when
    a second passes in between. Blank both out before comparing; other formats pass through unchanged."""
    content = PDF_TIMESTAMP.sub(b"/CreationDate (D:0)", content)
    return PDF_FILE_ID.sub(b"/ID [<0><0>]", content)


def load(path: Path) -> dict:
    data = json.loads(path.read_text())
    return data.get("report", data)


def reports() -> list[dict]:
    return [r for r in map(load, REPORT_FILES) if "sections" in r]


def cited_ids(report: dict) -> set[int]:
    found: set[int] = set()
    for section in report["sections"]:
        for group in CITATION.findall(section["text"]):
            found |= {int(n) for n in group.split(",")}
    return found


def squash(text: str) -> str:
    return " ".join(text.split())


def pdf_text_and_links(data: bytes) -> tuple[str, list[str]]:
    reader = PdfReader(BytesIO(data))
    text = squash(" ".join(page.extract_text() for page in reader.pages))
    links = []
    for page in reader.pages:
        for annotation in page.get("/Annots") or []:
            action = annotation.get_object().get("/A")
            if action and "/URI" in action:
                links.append(str(action["/URI"]))
    return text, links


def docx_parts(data: bytes):
    doc = read_docx(BytesIO(data))
    links = [rel.target_ref for rel in doc.part.rels.values() if rel.reltype.endswith("/hyperlink")]
    return doc, squash("\n".join(p.text for p in doc.paragraphs)), links


def report_with(**changes) -> dict:
    report = copy.deepcopy(load(Path("contracts/samples/research_normal.json")))
    report.update(changes)
    return report


# ---- every format, every sample report ----


@pytest.mark.parametrize("report", reports(), ids=lambda r: r["report_id"])
def test_markdown_has_every_section_and_every_cited_source(report: dict) -> None:
    text = export_report(report, "md").decode("utf-8")
    assert text.startswith(f"# {squash(report['title'])}\n")
    for section in report["sections"]:
        assert f"## {section['index']}. {squash(section['title'])}" in text
    for source_id in cited_ids(report):
        assert f"\n- [{source_id}] " in text, f"[{source_id}] is cited but has no source line"
    for source in report["sources"]:
        assert source["url"] in text


@pytest.mark.parametrize("report", reports(), ids=lambda r: r["report_id"])
def test_word_has_headings_text_and_a_link_for_every_source(report: dict) -> None:
    doc, text, links = docx_parts(export_report(report, "docx"))
    assert doc.core_properties.title == squash(report["title"])
    headings = [p.text for p in doc.paragraphs if p.style.name.startswith("Heading")]
    assert headings[: len(report["sections"])] == [f"{s['index']}. {squash(s['title'])}" for s in report["sections"]]
    for section in report["sections"]:
        assert squash(section["text"])[:80] in text
    for source_id in cited_ids(report):
        assert f"[{source_id}] " in text
    assert sorted(links) == sorted(s["url"] for s in report["sources"])


@pytest.mark.parametrize("report", reports(), ids=lambda r: r["report_id"])
def test_pdf_has_every_section_every_cited_source_and_working_links(report: dict) -> None:
    data = export_report(report, "pdf")
    assert data.startswith(b"%PDF-")
    text, links = pdf_text_and_links(data)
    for section in report["sections"]:
        assert squash(section["title"]) in text
        assert squash(section["text"])[:60] in text
    for source_id in cited_ids(report):
        assert f"[{source_id}] " in text
    assert sorted(set(links)) == sorted({s["url"] for s in report["sources"]})


@pytest.mark.parametrize("fmt", FORMATS)
def test_exporting_never_changes_the_report(fmt: str) -> None:
    report = load(Path("contracts/samples/research_broken_source.json"))
    before = copy.deepcopy(report)
    export_report(report, fmt)
    assert report == before


# ---- content details ----


def test_special_characters_print_and_missing_ones_become_a_question_mark() -> None:
    sentence = "Prices rose 5% to £20 (€23) at 20°C, 10² units – ‘quoted’ “text”."
    report = report_with(title="Prices — in Tōkyō")
    report["sections"][0]["text"] = sentence + " [1]"
    report["sources"][0]["title"] = "東京 market report"
    pdf_text, _ = pdf_text_and_links(export_report(report, "pdf"))
    assert sentence in pdf_text and "Prices — in Tōkyō" in pdf_text
    assert "[1] ?? market report" in pdf_text, "a character the font lacks is shown as '?', not as an empty box"
    assert "東京 market report" in export_report(report, "md").decode()
    assert "東京 market report" in docx_parts(export_report(report, "docx"))[1], "Word keeps every character"


def test_the_text_nb_is_not_replaced_by_a_page_count() -> None:
    report = report_with()
    report["sections"][0]["text"] = "The {nb} marker stays as written [1]."
    assert "The {nb} marker stays as written [1]." in pdf_text_and_links(export_report(report, "pdf"))[0]


def test_control_characters_are_dropped_so_word_files_still_open() -> None:
    report = report_with(title="Bad\x00 title\x0b")
    report["sections"][0]["text"] = "Odd\x1b text\x07 here [1]."
    doc, text, _ = docx_parts(export_report(report, "docx"))
    assert doc.core_properties.title == "Bad title" and "Odd text here [1]." in text
    assert "Bad title" in pdf_text_and_links(export_report(report, "pdf"))[0]


def test_an_empty_section_keeps_its_fixed_text_shown_in_grey_italics() -> None:
    report = load(Path("contracts/samples/research_no_info_section.json"))
    fixed = next(s["text"] for s in report["sections"] if s["status"] == "no_info")
    assert f"*{fixed}*" in export_report(report, "md").decode()
    doc, _, _ = docx_parts(export_report(report, "docx"))
    paragraph = next(p for p in doc.paragraphs if p.text == fixed)
    assert all(run.italic for run in paragraph.runs)
    assert fixed in pdf_text_and_links(export_report(report, "pdf"))[0]


def test_markdown_cannot_be_turned_into_html_or_broken_links() -> None:
    report = report_with(title="<script>alert(1)</script> report")
    report["sections"][0]["text"] = "# Not a heading, and <b>no html</b>, but 3 <5 stays [1]."
    report["sources"][0]["title"] = "A [bracketed] title"
    report["sources"][0]["url"] = "https://example.org/a path>"
    text = export_report(report, "md").decode()
    assert "# &lt;script>alert(1)&lt;/script> report" in text
    assert "\\# Not a heading, and &lt;b>no html&lt;/b>, but 3 <5 stays [1]." in text
    assert "- [1] [A \\[bracketed\\] title](<https://example.org/a%20path%3E>)" in text


def test_only_web_addresses_become_links() -> None:
    report = report_with()
    report["sources"][0]["url"] = "javascript:alert(1)"
    for fmt in ("pdf", "docx"):
        links = pdf_text_and_links(export_report(report, fmt))[1] if fmt == "pdf" else docx_parts(
            export_report(report, fmt))[2]  # fmt: skip
        assert "javascript:alert(1)" not in links
    assert "](<javascript" not in export_report(report, "md").decode()


def test_h5_analysis_sections_are_added_before_the_sources() -> None:
    analysis = [Section(number=1, title="Sentiment", paragraphs=["Mostly positive coverage [1]."])]
    report = report_with()
    md = export_report(report, "md", analysis=analysis).decode()
    assert md.index("## Analysis") < md.index("### 1. Sentiment") < md.index("## Sources")
    _, text, _ = docx_parts(export_report(report, "docx", analysis=analysis))
    assert text.index("Analysis") < text.index("1. Sentiment") < text.index("Sources")
    pdf_text = pdf_text_and_links(export_report(report, "pdf", analysis=analysis))[0]
    assert pdf_text.index("1. Sentiment") < pdf_text.index("Sources")
    assert "Analysis" not in export_report(report, "md").decode(), "nothing is added without an analysis"


def test_a_long_report_with_25_sources_spans_pages_with_page_numbers() -> None:
    reader = PdfReader(BytesIO(export_report(load(Path("contracts/samples/edge_25_sources.json")), "pdf")))
    assert len(reader.pages) >= 2
    assert all(f"page {n}" in page.extract_text() for n, page in enumerate(reader.pages, start=1))


def test_unknown_formats_are_refused() -> None:
    with pytest.raises(ValueError):
        export_report(report_with(), "exe")


def test_prepare_reads_the_report_as_written() -> None:
    doc = prepare(load(Path("contracts/samples/research_normal.json")))
    assert doc.title == "Electric scooters in Testland" and doc.topic == "" and doc.date == "2026-12-01"
    assert [s.id for s in doc.sources] == list(range(1, len(doc.sources) + 1))
    assert doc.meta == f"Research report · 2026-12-01 · {len(doc.sources)} sources"


# ---- file names ----


@pytest.mark.parametrize(
    ("title", "updated", "name"),
    [
        ("Japan's 4-Day Work Week Experiments", "2026-11-29T10:00", "japans-4-day-work-week-experiments-2026-11-29"),
        ("Café prices in São Paulo / 2026!", "2026-11-29", "cafe-prices-in-sao-paulo-2026-2026-11-29"),
        ("東京", "2026-11-29", "report-2026-11-29"),
        ("", "", "report"),
        ("word " * 30, "2026-11-29", "-".join(["word"] * 12) + "-2026-11-29"),
        ('a"b\\c/../d', "not a date", "a-b-c-d"),
    ],
)
def test_file_names_are_short_safe_and_readable(title: str, updated: str, name: str) -> None:
    report = {"title": title, "topic": "", "updated_at": updated}
    for fmt in FORMATS:
        assert filename_for(report, fmt) == f"{name}.{fmt}"


def test_the_topic_names_the_file_when_there_is_no_title() -> None:
    assert filename_for({"title": "", "topic": "Solar power", "updated_at": ""}, "md") == "solar-power.md"


# ---- the route (H4) ----


class FakeRunner:
    def __init__(self) -> None:
        self.reports: dict[str, dict | None] = {}

    def start(self, topic: str, options: object = None, idempotency_key: str | None = None) -> dict:
        run_id = uuid.uuid4().hex[:12]
        self.reports[run_id] = report_with(report_id=run_id, title=topic)
        return {"run_id": run_id, "status": "planning"}

    def report(self, run_id: str) -> dict | None:
        if run_id not in self.reports:
            raise errors.ResearchError(errors.E_RUN_NOT_FOUND)
        return self.reports[run_id]


@pytest.fixture
def runner() -> FakeRunner:
    return FakeRunner()


@pytest.fixture
def client(runner: FakeRunner, tmp_path: Path):
    store = AccountStore(tmp_path / "accounts.sqlite")
    app.dependency_overrides[get_runner] = lambda: runner
    app.dependency_overrides[auth.get_accounts] = lambda: store
    with TestClient(app, raise_server_exceptions=False) as test_client:
        test_client.store = store
        yield test_client
    app.dependency_overrides.pop(get_runner, None)
    app.dependency_overrides.pop(auth.get_accounts, None)


@pytest.mark.parametrize("fmt", FORMATS)
def test_the_route_sends_the_file_with_its_name_and_type(client: TestClient, runner: FakeRunner, fmt: str) -> None:
    run_id = client.post("/api/research", json={"topic": "Electric scooters"}).json()["run_id"]
    response = client.get(f"/api/research/{run_id}/report/download", params={"format": fmt})
    assert response.status_code == 200
    assert response.headers["content-type"].split(";")[0] == FORMATS[fmt].split(";")[0]
    expected_name = filename_for(runner.reports[run_id], fmt)
    assert response.headers["content-disposition"] == f'attachment; filename="{expected_name}"'
    assert response.headers["cache-control"] == "no-store"
    assert without_timestamp(response.content) == without_timestamp(export_report(runner.reports[run_id], fmt))


def test_pdf_is_the_default_and_the_format_is_not_case_sensitive(client: TestClient) -> None:
    run_id = client.post("/api/research", json={"topic": "Electric scooters"}).json()["run_id"]
    assert client.get(f"/api/research/{run_id}/report/download").content.startswith(b"%PDF-")
    assert client.get(f"/api/research/{run_id}/report/download?format=DOCX").status_code == 200


def test_the_route_errors_are_plain_and_never_raw(client: TestClient, runner: FakeRunner, monkeypatch) -> None:
    run_id = client.post("/api/research", json={"topic": "Electric scooters"}).json()["run_id"]
    bad = client.get(f"/api/research/{run_id}/report/download?format=exe")
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "E_INVALID_INPUT"
    missing = client.get("/api/research/nope/report/download")
    assert missing.status_code == 404 and missing.json()["detail"]["code"] == errors.E_RUN_NOT_FOUND
    runner.reports[run_id] = None
    early = client.get(f"/api/research/{run_id}/report/download")
    assert early.status_code == 409 and early.json()["detail"]["message"] == "The report is not ready yet."

    def broken(report: dict, fmt: str) -> bytes:
        raise RuntimeError("secret internal detail")

    runner.reports[run_id] = report_with()
    monkeypatch.setattr(research_api, "export_report", broken)
    failed = client.get(f"/api/research/{run_id}/report/download")
    assert failed.status_code == 500 and failed.json()["detail"]["code"] == "E_EXPORT_FAILED"
    assert "secret" not in failed.text


def test_with_accounts_on_only_the_owner_can_download(client: TestClient, monkeypatch) -> None:
    monkeypatch.setattr(settings, "accounts_required", True)
    store = client.store
    asha, bilal = store.create_user("asha", "correct horse battery"), store.create_user("bilal", "another fine one")
    client.cookies.set(auth.COOKIE, store.new_session(asha.id, 1))
    run_id = client.post("/api/research", json={"topic": "Electric scooters"}).json()["run_id"]
    path = f"/api/research/{run_id}/report/download?format=md"
    assert client.get(path).status_code == 200
    client.cookies.clear()
    assert client.get(path).status_code == 401
    client.cookies.set(auth.COOKIE, store.new_session(bilal.id, 1))
    other, missing = client.get(path), client.get("/api/research/does-not-exist/report/download?format=md")
    assert other.status_code == missing.status_code == 404 and other.json() == missing.json()
