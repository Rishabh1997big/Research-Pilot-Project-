"""Task T15 step 1: `answer_question` and `retrieve_only`, the entry points for evaluation and integration."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import pytest

from app.chatbot import deps as deps_module
from app.chatbot.chat import routing
from app.chatbot.chat.engine import LangGraphEngine
from app.chatbot.config import PROJECT_ROOT
from app.chatbot.deps import Components
from app.chatbot.kb.answer import answer_question, retrieve_only
from app.chatbot.kb.ingest import ingest_report
from app.chatbot.kb.schema import parse_report
from app.chatbot.models import Message
from app.chatbot.vectordb.retriever import get_retriever
from app.chatbot.vectordb.store import JsonVectorStore
from tests.chatbot.fakes import FakeChatModel, HashEmbedder, StaticRetriever

FIXTURES = PROJECT_ROOT / "eval" / "fixtures" / "reports"
EV, CODING = "synthetic-ev-2w", "synthetic-ai-coding"


@pytest.fixture()
def components(tmp_path: Path) -> Components:
    store = JsonVectorStore(tmp_path / "store")
    for name in (EV, CODING):
        report = parse_report(json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8")))
        ingest_report(report, embedder=HashEmbedder(), store=store)
    retriever = get_retriever(store=store, embedder=HashEmbedder(), k=4)
    engine = LangGraphEngine(FakeChatModel(reply="It pays 15,000 rupees [E1]."), retriever, [], router=True)
    return Components(engine=engine, store=store, retriever=retriever)


def test_answerable_question_returns_an_answer_with_sources(components: Components) -> None:
    result = answer_question("What does the Clean Ride subsidy pay?", EV, components=components)
    assert result.answer == "It pays 15,000 rupees [E1]."
    assert result.sources and all(s.chunk_id.startswith(f"{EV}:") and s.urls for s in result.sources)


def test_must_refuse_question_gets_the_fixed_reply() -> None:
    llm = FakeChatModel()
    comps = Components(engine=LangGraphEngine(llm, StaticRetriever([]), [], router=True))
    result = answer_question("What is the capital of France?", EV, components=comps)
    assert result.answer == routing.REPORT_NOT_FOUND_ANSWER and result.sources == [] and llm.calls == []


def test_a_blocked_question_never_reaches_the_engine() -> None:
    llm = FakeChatModel()
    comps = Components(engine=LangGraphEngine(llm, StaticRetriever([]), [], router=True))
    result = answer_question("my number is 9876543210", EV, components=comps)
    assert result.answer and result.sources == [] and llm.calls == []


def test_emails_are_redacted_like_in_a_real_chat() -> None:
    static = StaticRetriever([])
    comps = Components(engine=LangGraphEngine(FakeChatModel(), static, [], router=True))
    answer_question("Who is press@example.com?", CODING, components=comps)
    assert static.queries == ["Who is [email removed]?"]


def test_history_is_used_for_follow_ups(components: Components) -> None:
    history = [Message(role="user", content="What does section 3 say?"), Message(role="assistant", content="It pays.")]
    result = answer_question("and its cost?", EV, history=history, components=components)
    assert result.answer


def test_every_call_gets_its_own_session_id() -> None:
    seen: list[str] = []

    class Spy:
        graph: Any = None

        def invoke(self, message: str, history: list[Message], session_id: str, report_id: str | None = None) -> Any:
            seen.append(session_id)
            from app.chatbot.models import EngineResult

            return EngineResult(answer="ok")

    comps = Components(engine=Spy())  # type: ignore[arg-type]
    answer_question("q1", EV, components=comps)
    answer_question("q2", EV, components=comps)
    answer_question("q3", EV, components=comps, session_id="fixed")
    assert seen[0] != seen[1] and all(s.startswith("eval-") for s in seen[:2]) and seen[2] == "fixed"


def test_retrieve_only_keeps_to_the_report(components: Components) -> None:
    hits = retrieve_only("Python teams adoption", CODING, k=3, components=components)
    assert 0 < len(hits) <= 3 and all(h.chunk.metadata["report_id"] == CODING for h in hits)
    assert retrieve_only("Python teams adoption", "unknown-report", components=components) == []


@pytest.mark.parametrize("bad", ["", "../x", "a b"])
def test_invalid_report_ids_are_refused(components: Components, bad: str) -> None:
    with pytest.raises(ValueError):
        answer_question("q", bad, components=components)
    with pytest.raises(ValueError):
        retrieve_only("q", bad, components=components)


def test_retrieve_only_without_search_explains_why() -> None:
    comps = Components(engine=LangGraphEngine(FakeChatModel(), None, []), missing={"vector_store": "not configured"})
    with pytest.raises(RuntimeError, match="vector_store: not configured"):
        retrieve_only("q", EV, components=comps)


def test_default_components_are_built_once_even_from_many_threads(monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[int] = []

    def fake_build() -> Components:
        built.append(1)
        return Components(engine=LangGraphEngine(FakeChatModel(), StaticRetriever([]), [], router=True))

    monkeypatch.setattr(deps_module, "_SHARED", None)
    monkeypatch.setattr(deps_module, "build_components", fake_build)
    threads = [threading.Thread(target=answer_question, args=("hello", EV)) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert built == [1]
