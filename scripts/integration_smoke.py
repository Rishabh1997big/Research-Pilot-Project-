"""Real-stack smoke test of the research agent -> chatbot hand-off (no AI model calls, no cost).

    uv run python scripts/integration_smoke.py

Takes every sample report in contracts/samples/ (what the research agent exports) and runs it through the REAL chatbot
stack: the real embedding model, Chroma, hybrid keyword + meaning search and the reranker. Only the AI model is a
stand-in, so nothing is spent. It uses a temporary data folder and never touches data/chatbot.

Checks per report: it is saved with a source on every fact-bearing chunk; a question built from each written section
finds that section; an off-topic question gets the fixed "not in the report" reply without a model call; the report can
be deleted again. Exit code 1 if any check fails.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = tempfile.mkdtemp(prefix="researchpilot-smoke-")
os.environ["CHATBOT_DATA_DIR"] = TMP  # before the chatbot settings are read
os.environ["LANGSMITH_TRACING"] = "false"
for name, value in {"CHECKPOINTING": "off", "MEMORY_SUMMARY": "false", "MEMORY_FACTS": "false"}.items():
    os.environ[name] = value

from app.chatbot import bridge, deps  # noqa: E402
from app.chatbot.chat import routing  # noqa: E402
from app.chatbot.chat.engine import LangGraphEngine  # noqa: E402
from app.chatbot.kb.answer import answer_question, retrieve_only  # noqa: E402
from app.chatbot.kb.ingest import delete_report, report_chunk_count  # noqa: E402
from tests.chatbot.fakes import FakeChatModel  # noqa: E402

FIXED = {
    "No reliable information found for this section.",
    "This section could not be written. Please try a change request for this section.",
    "This section was not researched because the time or cost limit was reached.",
}


def main() -> int:
    samples = sorted((ROOT / "contracts" / "samples").glob("*.json"))
    if not samples:
        print("No samples in contracts/samples/")
        return 1
    started = time.time()
    components = deps.shared_components()
    print(f"components built in {time.time() - started:.1f}s; missing: {components.missing or 'nothing'}")
    stand_in = FakeChatModel(reply="stand-in answer [E1].")
    components.engine = LangGraphEngine(stand_in, components.retriever, [], router=True)
    failures = 0
    for path in samples:
        report = json.loads(path.read_text(encoding="utf-8"))
        rid = report["report_id"]
        result = bridge.ingest_research_report(report)
        chunks = components.store.all_chunks({"report_id": rid})
        bare = [c.metadata["section_id"] for c in chunks if c.text not in FIXED and not c.metadata["source_urls"]]
        ok = result.chunks == report_chunk_count(rid, components.store) > 0 and not bare
        print(f"{'OK ' if ok else 'BAD'} {path.name}: {result.chunks} chunks, facts without a source: {bare or 'none'}")
        failures += not ok
        for section in report["sections"]:
            if section["text"] in FIXED:
                continue
            hits = retrieve_only(section["title"], rid, components=components)
            found = bool(hits) and any(h.chunk.metadata["section_id"] == section["section_id"] for h in hits[:2])
            failures += not found
            top = [h.chunk.metadata["section_id"] for h in hits]
            print(f"   {'OK ' if found else 'MISS'} {section['title']!r} -> {top}")
        for question in ("What is the capital of France?", "What is the recipe for biryani?"):
            reply = answer_question(question, rid, components=components)
            refused = reply.answer == routing.REPORT_NOT_FOUND_ANSWER
            failures += not refused
            print(f"   {'OK  ' if refused else 'WEAK'} refuses: {question}")
        delete_report(rid, store=components.store, registry=bridge.shared_registry())
        gone = report_chunk_count(rid, components.store) == 0
        failures += not gone
        print(f"   {'OK ' if gone else 'BAD'} deleted")
    print("RESULT:", "all checks passed" if not failures else f"{failures} check(s) failed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
