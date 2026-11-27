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
def test_check_3_the_chatbot_answers_from_the_report(path):
    pytest.skip("needs the chatbot's answer_question (tracker T14 and T19), not built yet")
