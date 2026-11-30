"""Shared contract test (CONTRACT_FREEZE section 5): every research-agent export in contracts/samples/ must follow the
frozen report contract AND go through the chatbot's checks and ingestion. Runs with fakes only (no network, no keys).

Add a new sample to contracts/samples/ and this test checks it automatically.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from app.chatbot.chat import routing
from app.chatbot.chat.engine import LangGraphEngine
from app.chatbot.config import PROJECT_ROOT
from app.chatbot.deps import Components
from app.chatbot.kb.answer import answer_question
from app.chatbot.kb.ingest import ingest_report, report_chunk_count
from app.chatbot.kb.schema import ID_PATTERN, cited_source_ids, parse_report
from app.chatbot.vectordb.retriever import get_retriever
from app.chatbot.vectordb.store import JsonVectorStore
from tests.chatbot.fakes import FakeChatModel, HashEmbedder, StaticRetriever

SAMPLES = sorted((PROJECT_ROOT / "contracts" / "samples").glob("*.json"))
FIXED_TEXTS = {
    "No reliable information found for this section.",
    "This section could not be written. Please try a change request for this section.",
    "This section was not researched because the time or cost limit was reached.",
}
INTERNAL_MARKER = re.compile(r"\[S\d+\]")
pytestmark = pytest.mark.skipif(not SAMPLES, reason="no research-agent samples in contracts/samples/ yet")


def _load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _section_problems(section: dict[str, Any], source_ids: list[int]) -> list[str]:
    sid, text = section.get("section_id"), section.get("text", "")
    ids = cited_source_ids(text)
    problems = []
    if INTERNAL_MARKER.search(text):
        problems.append(f"{sid}: internal [S#] marker in the export")
    if missing := [i for i in ids if i not in source_ids]:
        problems.append(f"{sid}: cites missing source(s) {missing}")
    if text in FIXED_TEXTS and ids:
        problems.append(f"{sid}: a fixed text must not carry citations")
    if section.get("status") in {"failed", "no_info", "skipped"} and text not in FIXED_TEXTS:
        problems.append(f"{sid}: status {section.get('status')} but not a fixed text")
    return problems


def contract_problems(data: dict[str, Any]) -> list[str]:
    """The frozen contract's SENDER-side rules (the ones the chatbot is lenient about), as a list of problems."""
    problems: list[str] = []
    if not ID_PATTERN.match(str(data.get("report_id", ""))):
        problems.append("report_id does not match the id pattern")
    source_ids = [s["id"] for s in data.get("sources", [])]
    if source_ids != list(range(1, len(source_ids) + 1)):
        problems.append(f"source ids are not 1..N in order: {source_ids}")
    cited: set[int] = set()
    for section in data.get("sections", []):
        problems += _section_problems(section, source_ids)
        cited.update(cited_source_ids(section.get("text", "")))
    if uncited := sorted(set(source_ids) - cited):
        problems.append(f"source(s) never cited: {uncited}")
    for source in data.get("sources", []):
        if source.get("status") == "broken":
            problems.append(f"source {source['id']} is broken but still in sources (belongs in removed_sources)")
    return problems


@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.stem)
def test_sample_follows_the_frozen_contract(path: Path) -> None:
    assert contract_problems(_load(path)) == []


@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.stem)
def test_sample_passes_the_chatbot_checks(path: Path) -> None:
    report = parse_report(_load(path))  # raises with every problem listed if anything is wrong
    assert report.sections and report.title


@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.stem)
def test_sample_ingests_with_sources_on_every_written_chunk(path: Path, tmp_path: Path) -> None:
    data = _load(path)
    report = parse_report(data)
    store = JsonVectorStore(tmp_path / "store")
    result = ingest_report(report, embedder=HashEmbedder(), store=store)
    assert result.chunks == report_chunk_count(report.report_id, store) > 0
    chunks = store.all_chunks({"report_id": report.report_id})
    assert {c.metadata["section_id"] for c in chunks} == {s.section_id for s in report.sections}
    urls = {s.url for s in report.sources}
    for chunk in chunks:
        assert chunk.metadata["unknown_source_ids"] == [], f"{chunk.id} cites a missing source"
        assert set(chunk.metadata["source_urls"]) <= urls
        if chunk.text not in FIXED_TEXTS:
            assert chunk.metadata["source_urls"], f"{chunk.id} states facts but has no source"


@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.stem)
def test_sample_can_be_chatted_with(path: Path, tmp_path: Path) -> None:
    report = parse_report(_load(path))
    store = JsonVectorStore(tmp_path / "store")
    ingest_report(report, embedder=HashEmbedder(), store=store)
    retriever = get_retriever(store=store, embedder=HashEmbedder(), k=4)
    engine = LangGraphEngine(FakeChatModel(reply="answer [E1]."), retriever, [], router=True)
    question = report.sections[-1].title
    result = answer_question(question, report.report_id, components=Components(engine=engine, retriever=retriever))
    assert result.sources and all(s.chunk_id.startswith(f"{report.report_id}:") and s.section for s in result.sources)
    refuse = Components(engine=LangGraphEngine(FakeChatModel(), StaticRetriever([]), [], router=True))
    assert answer_question("What is the capital of France?", report.report_id, components=refuse).answer == (
        routing.REPORT_NOT_FOUND_ANSWER
    )


def test_the_contract_check_catches_real_mistakes() -> None:
    bad = {
        "report_id": "abc",
        "sections": [
            {"section_id": "s1", "text": "Fact [S1]. Other [5].", "status": "written"},
            {"section_id": "s2", "text": "No reliable information found for this section. [1]", "status": "no_info"},
        ],
        "sources": [{"id": 1, "url": "https://x", "status": "broken"}, {"id": 3, "url": "https://y"}],
    }
    problems = " | ".join(contract_problems(bad))
    for expected in ("not 1..N", "internal [S#]", "missing source(s) [5]", "not a fixed text", "never cited",
                     "broken"):
        assert expected in problems
