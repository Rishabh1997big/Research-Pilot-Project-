"""Integration: a research run delivers its finished report to the chatbot, and the chatbot answers questions about it.

Everything runs with stand-ins (a scripted web, a scripted AI model, a hash embedder, a JSON vector store), so these
tests need no network and no API keys, and they are exact. The real services are covered by
scripts/integration_smoke.py.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.agents.research.evaluate import run_research_sync
from app.agents.research.export import validate_report_json
from app.api.main import app
from app.chatbot import deps
from app.chatbot.chat import routing
from app.chatbot.chat.engine import LangGraphEngine
from app.chatbot.kb.answer import answer_question
from app.chatbot.kb.ingest import ingest_report, report_chunk_count
from app.chatbot.kb.registry import ReportRegistry
from app.chatbot.kb.schema import parse_report
from app.chatbot.vectordb.store import JsonVectorStore
from tests.chatbot.fakes import FakeChatModel, HashEmbedder, StaticRetriever
from tests.research.world import World

TOPIC = "Electric scooters in Testland"
OVERRIDES = {"verify_enabled": False, "kb_mode": "inprocess"}


def _run(config: Any, research_kwargs: Any, **extra: Any) -> tuple[Any, World]:
    world = World()
    result = run_research_sync(TOPIC, OVERRIDES, config=config, **research_kwargs(world), **extra)
    return result, world


def test_a_finished_report_reaches_the_chatbot(config: Any, research_kwargs: Any, chatbot_stack: dict) -> None:
    result, _ = _run(config, research_kwargs)
    report = result.report_json
    assert result.status == "completed" and validate_report_json(report) == []
    assert "kb_delivery_failed" not in result.warnings and not any("kb" in w for w in result.warnings)

    registry: ReportRegistry = chatbot_stack["registry"]
    store: JsonVectorStore = chatbot_stack["store"]
    assert registry.exists(report["report_id"])
    record = registry.record(report["report_id"])
    assert record.chunk_count == report_chunk_count(report["report_id"], store) > 0
    assert [s.text for s in record.report.sections] == [s["text"] for s in report["sections"]]
    urls = {s["url"] for s in report["sources"]}
    for chunk in store.all_chunks({"report_id": report["report_id"]}):
        assert chunk.metadata["unknown_source_ids"] == [] and set(chunk.metadata["source_urls"]) <= urls
        assert chunk.metadata["source_urls"], "every chunk of a fully written report has a source"


def test_the_chatbot_answers_from_the_delivered_report(config: Any, research_kwargs: Any, chatbot_stack: dict) -> None:
    result, _ = _run(config, research_kwargs)
    report = result.report_json
    for section in report["sections"]:
        answer = answer_question(section["title"], report["report_id"])  # the process-wide components
        assert answer.answer == "From the report [E1]."
        assert answer.sources, section["title"]
        assert all(s.chunk_id.startswith(f"{report['report_id']}:") for s in answer.sources)
        assert all(s.urls and s.section.startswith("Section ") for s in answer.sources)


def test_off_topic_questions_are_refused_without_the_model(
    config: Any, research_kwargs: Any, chatbot_stack: dict
) -> None:
    result, _ = _run(config, research_kwargs)
    llm = FakeChatModel()
    refuse = deps.Components(engine=LangGraphEngine(llm, StaticRetriever([]), [], router=True))
    reply = answer_question("What is the capital of France?", result.report_json["report_id"], components=refuse)
    assert reply.answer == routing.REPORT_NOT_FOUND_ANSWER and reply.sources == [] and llm.calls == []


def test_a_change_request_replaces_the_report_without_duplicates(
    config: Any, research_kwargs: Any, chatbot_stack: dict, tmp_path: Path
) -> None:
    world = World(titles=("Market size", "Key players", "Charging network"))
    world.change_actions = [
        {"type": "shorten_section", "section_id": "1", "title": "", "instructions": "", "position": None, "message": ""}
    ]
    result = run_research_sync(
        TOPIC, OVERRIDES, change_requests=["Shorten section 1"], config=config, **research_kwargs(world)
    )
    report = result.report_json
    assert report["version"] == 2

    store: JsonVectorStore = chatbot_stack["store"]
    fresh = JsonVectorStore(tmp_path / "fresh")  # what a clean store holds for the FINAL report
    ingest_report(parse_report(report), embedder=HashEmbedder(), store=fresh)
    delivered = {c.id: c.text for c in store.all_chunks({"report_id": report["report_id"]})}
    expected = {c.id: c.text for c in fresh.all_chunks({"report_id": report["report_id"]})}
    assert delivered == expected, "the knowledge base holds exactly the final report: no stale or duplicate chunks"
    assert chatbot_stack["registry"].get(report["report_id"]).updated_at == report["updated_at"]


def test_two_reports_never_mix(config: Any, research_kwargs: Any, chatbot_stack: dict) -> None:
    first, _ = _run(config, research_kwargs)
    second, _ = _run(config, research_kwargs)
    assert first.report_json["report_id"] != second.report_json["report_id"]
    for result in (first, second):
        rid = result.report_json["report_id"]
        answer = answer_question(result.report_json["sections"][0]["title"], rid)
        assert {s.chunk_id.split(":")[0] for s in answer.sources} == {rid}


def test_a_broken_knowledge_base_never_fails_the_research_run(
    config: Any, research_kwargs: Any, chatbot_stack: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Down(HashEmbedder):
        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            raise RuntimeError("embedding service down")

    monkeypatch.setattr(chatbot_stack["components"], "embedder", Down())
    result, _ = _run(config, research_kwargs)
    assert result.status in {"completed", "completed_with_warnings"}
    assert validate_report_json(result.report_json) == []
    assert any("kb" in w or "deliver" in w.lower() for w in result.warnings), result.warnings
    assert not chatbot_stack["registry"].exists(result.report_json["report_id"])


def test_knowledge_base_off_delivers_nothing(config: Any, research_kwargs: Any, chatbot_stack: dict) -> None:
    world = World()
    off = {"verify_enabled": False, "kb_mode": "off"}
    result = run_research_sync(TOPIC, off, config=config, **research_kwargs(world))
    assert result.status == "completed" and chatbot_stack["registry"].list() == []


# --------------------------------------------------------------------------- one app, both halves


@pytest.fixture()
def client(chatbot_stack: dict, tmp_path: Path) -> TestClient:
    app.dependency_overrides[deps.get_components] = lambda: chatbot_stack["components"]
    app.dependency_overrides[deps.get_registry] = lambda: chatbot_stack["registry"]
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_one_app_serves_research_and_chatbot_routes(client: TestClient) -> None:
    paths = set(client.get("/openapi.json").json()["paths"])
    assert {"/api/research", "/api/sessions", "/api/reports", "/api/documents", "/health"} <= paths
    assert any(p.startswith("/api/sessions/{session_id}/messages") for p in paths)


def test_reports_api_round_trip_and_report_chat(client: TestClient, config: Any, research_kwargs: Any) -> None:
    result, _ = _run(config, research_kwargs)
    report = result.report_json
    rid = report["report_id"]
    first = client.put(f"/api/reports/{rid}", json=report)
    assert first.status_code == 200, first.text  # the run already delivered it: this is a replacement
    assert first.json()["chunk_count"] > 0 and first.json()["section_count"] == len(report["sections"])
    assert [r["report_id"] for r in client.get("/api/reports").json()] == [rid]

    session = client.post("/api/sessions", json={"report_id": rid})
    assert session.status_code == 201
    sid = session.json()["id"]
    reply = client.post(f"/api/sessions/{sid}/messages", json={"content": report["sections"][0]["title"]}).json()
    content = reply["assistant_message"]["content"]  # C1: the report's own numbers, each with a citation and link
    assert content.startswith("From the report [") and "[E" not in content
    assert reply["assistant_message"]["citations"] and all(c["url"] for c in reply["assistant_message"]["citations"])
    assert reply["assistant_message"]["sources"][0]["urls"]

    assert client.delete(f"/api/reports/{rid}").status_code == 204
    assert client.get(f"/api/reports/{rid}").status_code == 404
    assert client.delete(f"/api/reports/{rid}").status_code == 204  # deleting twice is fine
    assert client.post(f"/api/sessions/{sid}/messages", json={"content": "q"}).status_code == 409


def test_new_report_gets_201_and_bad_requests_get_the_standard_error(client: TestClient) -> None:
    sample = json.loads(Path("contracts/samples/research_normal.json").read_text(encoding="utf-8"))
    rid = sample["report_id"]
    assert client.put(f"/api/reports/{rid}", json=sample).status_code == 201
    assert client.put(f"/api/reports/{rid}", json=sample).status_code == 200

    mismatch = client.put("/api/reports/other-id", json=sample)
    assert mismatch.status_code == 400 and mismatch.json()["detail"]["code"] == "E_INVALID_INPUT"
    broken = {**sample, "report_id": "broken-1", "sections": [{**sample["sections"][0], "text": ""}]}
    bad = client.put("/api/reports/broken-1", json=broken)
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "E_INVALID_INPUT"
    assert "empty text" in bad.json()["detail"]["message"]
    huge = {**sample, "report_id": "huge-1", "sections": [{**sample["sections"][0], "text": "x" * 60_001}]}
    assert client.put("/api/reports/huge-1", json=huge).status_code == 413
    assert client.get("/api/reports/missing").json()["detail"]["code"] == "E_REPORT_NOT_FOUND"
    empty_message = client.post("/api/sessions/" + "a" * 32 + "/messages", json={"content": ""})
    assert empty_message.status_code == 422 and empty_message.json()["detail"]["code"] == "E_INVALID_INPUT"
