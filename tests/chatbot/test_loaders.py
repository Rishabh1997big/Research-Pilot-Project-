"""Every supported file type loads into text, chunks cleanly with the "auto" strategy, and uploads through the API."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.chatbot.ingest.loaders import SUPPORTED_SUFFIXES
from app.chatbot.ingest.pipeline import load_document
from app.chatbot.models import Document
from app.chatbot.vectordb.chunking import AutoChunker, get_chunker
from tests.chatbot.sample_files import write_docx, write_pdf


def _docx(path: Path) -> None:
    write_docx(
        path,
        [
            ("title", "Handbook"),
            ("h1", "Hours"),
            ("p", "Core hours are 10 to 16."),
            ("h1", "Pay"),
            ("p", "Paid monthly."),
            ("table", [["Item", "Cost"], ["Desk", "400 USD"]]),
            ("li", "First point"),
        ],
    )


def _pdf(path: Path) -> None:
    write_pdf(
        path, [["The audit covered 42 systems.", "No critical issues were found."], ["Backups restored in 3 hours."]]
    )


def _html(path: Path) -> None:
    path.write_text(
        "<html><head><title>T</title><script>var x=1</script></head><body><nav>menu</nav><h1>Rules</h1>"
        "<p>Be kind.</p><h2>Pay</h2><ul><li>One</li><li>Two</li></ul>"
        "<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table><footer>legal</footer></body></html>"
    )


MAKERS = {
    ".docx": _docx,
    ".pdf": _pdf,
    ".html": _html,
    ".htm": _html,
    ".csv": lambda p: p.write_text("name,role\nAda,Engineer\nBo,Designer\n"),
    ".json": lambda p: p.write_text(json.dumps({"items": [{"name": "Ada", "tags": ["a", "b"]}, {"name": "Bo"}]})),
    ".md": lambda p: p.write_text("# Title\n\nbody"),
    ".txt": lambda p: p.write_text("plain text"),
}


def test_every_supported_suffix_has_a_test_maker() -> None:
    assert set(MAKERS) == set(SUPPORTED_SUFFIXES)


@pytest.mark.parametrize("suffix", SUPPORTED_SUFFIXES)
def test_loads_and_chunks(tmp_path: Path, suffix: str) -> None:
    path = tmp_path / f"sample{suffix}"
    MAKERS[suffix](path)
    doc = load_document(path)
    assert doc.text.strip() and doc.source == path.name
    chunks = get_chunker("auto", 200, 20).chunk(doc)
    assert chunks and all(c.text.strip() and len(c.text) <= 200 for c in chunks)
    assert all(c.doc_id == doc.id and c.source == doc.source for c in chunks)


def test_docx_keeps_headings_and_tables(tmp_path: Path) -> None:
    path = tmp_path / "h.docx"
    _docx(path)
    text = load_document(path).text
    assert "# Hours" in text and "Desk | 400 USD" in text and "- First point" in text


def test_html_drops_noise_and_keeps_structure(tmp_path: Path) -> None:
    path = tmp_path / "p.html"
    _html(path)
    text = load_document(path).text
    assert "# Rules" in text and "## Pay" in text and "- One\n- Two" in text and "A | B\n1 | 2" in text
    assert "menu" not in text and "legal" not in text and "var x" not in text


def test_csv_rows_are_self_contained(tmp_path: Path) -> None:
    path = tmp_path / "r.csv"
    path.write_text("name,role\nAda,Engineer\nBo,Designer\n")
    assert load_document(path).text == "name: Ada; role: Engineer\n\nname: Bo; role: Designer"


def test_json_records_and_nested_values(tmp_path: Path) -> None:
    path = tmp_path / "r.json"
    MAKERS[".json"](path)
    assert load_document(path).text == "name: Ada; tags[0]: a; tags[1]: b\n\nname: Bo"


@pytest.mark.parametrize(
    ("name", "content"),
    [("scan.pdf", b"%PDF-1.4 not really"), ("bad.docx", b"not a zip"), ("bad.json", b"{oops"), ("empty.csv", b"")],
)
def test_broken_files_raise_value_error(tmp_path: Path, name: str, content: bytes) -> None:
    path = tmp_path / name
    path.write_bytes(content)
    with pytest.raises(ValueError):
        load_document(path)


@pytest.mark.parametrize("name", ["blank.md", "blank.txt"])
def test_a_blank_text_file_is_refused_not_silently_stored_as_nothing(tmp_path: Path, name: str) -> None:
    path = tmp_path / name
    path.write_text("  \n\n \n")
    with pytest.raises(ValueError, match="No readable text"):
        load_document(path)


def test_a_legacy_encoded_text_file_with_accents_is_read(tmp_path: Path) -> None:
    path = tmp_path / "cafe.txt"
    path.write_bytes("Le café est ouvert. La réunion est à dix heures. ".encode("cp1252") * 6)
    assert "café" in load_document(path).text and "\ufffd" not in load_document(path).text


@pytest.mark.parametrize("content", [b"abc\x00def" * 50, bytes(range(256)) * 20])
def test_a_real_binary_file_with_a_text_ending_is_still_refused(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "notes.txt"
    path.write_bytes(content)
    with pytest.raises(ValueError, match="binary"):
        load_document(path)


@pytest.mark.parametrize(
    ("source", "text", "expected"),
    [
        ("a.md", "# T\n\nbody", "heading"),
        ("a.docx", "# T\n\nbody", "heading"),
        ("a.docx", "just words", "recursive"),  # a "heading" type without headings is plain text
        ("a.html", "## S\n\nx", "heading"),
        ("a.pdf", "running text", "recursive"),
        ("a.csv", "name: a", "paragraph"),
        ("a.json", "name: a", "paragraph"),
        ("a.txt", "plain", "paragraph"),
        ("a.rst", "## S\n\nx", "heading"),
        ("a.rst", "plain", "recursive"),
        ("A.PDF", "running text", "recursive"),
    ],
)
def test_auto_picks_strategy_by_file_type(source: str, text: str, expected: str) -> None:
    assert AutoChunker(400, 50).strategy_for(Document(id="d", text=text, source=source)) == expected


def test_title_only_section_is_kept_with_the_next_one() -> None:
    doc = Document(
        id="d", text="# Postmortem\n\n## Summary\n\nCheckout was down.\n\n## Cause\n\nBad config.", source="a.md"
    )
    texts = [c.text for c in get_chunker("heading", 45, 0).chunk(doc)]  # small enough that sections stay apart
    assert texts == ["# Postmortem\n## Summary\nCheckout was down.", "## Cause\nBad config."]


def test_small_neighbouring_sections_are_packed_together_up_to_the_chunk_size() -> None:
    doc = Document(id="d", text="# A\n\nfirst\n\n## B\n\nsecond\n\n## C\n\nthird", source="a.md")
    packed = get_chunker("heading", 400, 0).chunk(doc)
    assert len(packed) == 1 and all(word in packed[0].text for word in ("first", "second", "third"))
    assert len(get_chunker("heading", 12, 0).chunk(doc)) > 1  # a smaller size splits them again


def test_a_bigger_chunk_size_gives_fewer_chunks_even_when_every_section_is_tiny() -> None:
    sections = "\n\n".join(f"## Topic {i}\n\nA short fact number {i}." for i in range(30))
    doc = Document(id="d", text=f"# Guide\n\n{sections}", source="a.md")
    small, large = (len(get_chunker("heading", size, 0).chunk(doc)) for size in (100, 300))
    assert large < small
    assert all(len(c.text) <= 100 for c in get_chunker("heading", 100, 0).chunk(doc))  # the limit still holds


def test_upload_accepts_a_word_file_and_rejects_exe(client: TestClient, tmp_path: Path) -> None:
    path = tmp_path / "policy.docx"
    _docx(path)
    ok = client.post("/api/documents", files={"file": ("policy.docx", path.read_bytes(), "application/octet-stream")})
    assert ok.status_code == 201
    bad = client.post("/api/documents", files={"file": ("virus.exe", b"MZ", "application/octet-stream")})
    assert bad.status_code == 400 and ".pdf" in bad.json()["detail"]
