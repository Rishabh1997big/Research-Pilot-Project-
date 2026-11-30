"""The shared contract test of the Report Contract Freeze: every file in contracts/samples/ must pass both sides.

A failure blocks merging either side (research agent or knowledge base/chatbot).
"""

import json
from pathlib import Path

import chromadb
import pytest
from chromadb.config import Settings as ChromaSettings

from app.agents.research.export import validate_report_json
from app.kb.ingest import collection_name, ingest_report, search_report
from app.kb.schema import Report
from tests.test_kb_ingest import FakeEmbedder

SAMPLES = sorted((Path(__file__).resolve().parent.parent / "contracts" / "samples").glob("*.json"))


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_there_are_samples():
    assert len(SAMPLES) >= 3


@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.name)
def test_check_1_the_research_contract_holds(path):
    assert validate_report_json(load(path)) == []


@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.name)
def test_check_2_the_chatbot_ingests_it_with_section_and_url_metadata(path):
    report = load(path)
    client = chromadb.EphemeralClient(settings=ChromaSettings(anonymized_telemetry=False, allow_reset=True))
    report_id = f"contract-{path.stem}"

    stored = ingest_report({**report, "report_id": report_id}, client=client, embedder=FakeEmbedder())

    assert Report.model_validate(report).sections
    assert stored > 0
    chunks = client.get_collection(collection_name(report_id)).get(include=["metadatas"])["metadatas"]
    titles = {s["section_id"]: s["title"] for s in report["sections"]}
    urls = {s["id"]: s["url"] for s in report["sources"]}
    for metadata in chunks:
        assert metadata["section_title"] == titles[metadata["section_id"]]
        assert metadata.get("urls", []) == [urls[n] for n in metadata.get("source_ids", [])]
    first = report["sections"][0]
    hits = search_report(report_id, first["title"], k=1, client=client, embedder=FakeEmbedder())
    assert hits and hits[0]["metadata"]["section_id"] in titles


@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.name)
def test_check_3_the_chatbot_answers_from_the_report(path, tmp_path):
    """The chatbot (app/chatbot) answers a question about the sample with sources from the right report and refuses an
    off-topic question with the fixed "not in the report" reply. Fakes only: stand-in AI model and embedder."""
    from app.chatbot import deps
    from app.chatbot.chat import routing
    from app.chatbot.chat.engine import LangGraphEngine
    from app.chatbot.kb.answer import answer_question
    from app.chatbot.kb.ingest import ingest_report as chatbot_ingest
    from app.chatbot.kb.schema import parse_report
    from app.chatbot.vectordb.retriever import get_retriever
    from app.chatbot.vectordb.store import JsonVectorStore
    from tests.chatbot.fakes import FakeChatModel, HashEmbedder, StaticRetriever

    report = parse_report(load(path))
    store = JsonVectorStore(tmp_path / "store")
    chatbot_ingest(report, embedder=HashEmbedder(), store=store)
    retriever = get_retriever(store=store, embedder=HashEmbedder(), k=4)
    engine = LangGraphEngine(FakeChatModel(reply="From the report [E1]."), retriever, [], router=True)
    comps = deps.Components(engine=engine, retriever=retriever, store=store)

    answered = answer_question(report.sections[-1].title, report.report_id, components=comps)
    assert answered.answer == "From the report [E1]."
    assert answered.sources
    assert all(x.chunk_id.startswith(f"{report.report_id}:") and x.section for x in answered.sources)

    refuse = deps.Components(engine=LangGraphEngine(FakeChatModel(), StaticRetriever([]), [], router=True))
    assert answer_question("What is the capital of France?", report.report_id, components=refuse).answer == (
        routing.REPORT_NOT_FOUND_ANSWER
    )
