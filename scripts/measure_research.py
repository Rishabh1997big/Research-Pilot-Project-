"""Step 1 baseline: time real research runs step by step and score the reports (needs keys in .env; costs AI calls).

    uv run python scripts/measure_research.py --topics t27,t17,t19          # topic ids from eval/topics.json
    uv run python scripts/measure_research.py --topics t27 --no-coverage   # skip the one AI coverage call per report

For each topic: runs the research agent in-process (outline approved at once, so "after approval" times start at the
approval), records every progress event with a precise clock, counts HTTP calls per AI provider and how many were
rate-limited (429), and scores the report with eval/metrics/report_metrics.py. The page and search cache is OFF, so
every run fetches the web like a first run. Nothing secret is printed. Results go to eval/results/research_<time>.json
and .md.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import threading
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.agents.research import events  # noqa: E402
from eval.metrics.report_metrics import judge_coverage, measure_report  # noqa: E402

RESULTS = ROOT / "eval" / "results"
API_HOSTS = {"api.groq.com": "groq", "generativelanguage.googleapis.com": "gemini", "api.tavily.com": "tavily"}
HTTP_LINE = re.compile(r'HTTP Request: \w+ https?://([^/:\s]+)\S* "HTTP/[\d.]+ (\d{3})')


class TimedSink:
    """Records (seconds since start, type, data) for every progress event."""

    def __init__(self) -> None:
        self.start = time.perf_counter()
        self.events: list[tuple[float, str, dict[str, Any]]] = []
        self._lock = threading.Lock()
        self._inner = events.MemorySink()

    def append(self, run_id: str, type: str, data: dict[str, Any]) -> events.Event:
        with self._lock:
            self.events.append((time.perf_counter() - self.start, type, dict(data)))
        return self._inner.append(run_id, type, data)


class HttpCounter(logging.Handler):
    """Counts HTTP responses per host and status from the httpx/httpcore request log lines."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.calls: dict[str, Counter[str]] = defaultdict(Counter)

    def emit(self, record: logging.LogRecord) -> None:
        match = HTTP_LINE.search(record.getMessage())
        if match:
            host, status = match.groups()
            self.calls[API_HOSTS.get(host, "web pages")][status] += 1


def timeline(recorded: list[tuple[float, str, dict[str, Any]]]) -> dict[str, float | None]:
    """Seconds from the outline approval to each milestone (None when it never happened)."""

    def first(kind: str, after: float = 0.0) -> float | None:
        return next((t for t, k, _ in recorded if k == kind and t >= after), None)

    approved = first(events.OUTLINE_APPROVED)
    written = [t for t, k, _ in recorded if k == events.SECTION_WRITTEN]
    done = first(events.DONE) or (recorded[-1][0] if recorded else None)
    rel = lambda t: None if t is None or approved is None else round(t - approved, 1)  # noqa: E731
    return {
        "outline_ready_s": first(events.OUTLINE_READY) and round(first(events.OUTLINE_READY), 1),
        "first_search_done": rel(first(events.SEARCH_DONE, approved or 0)),
        "first_section_written": rel(min(written) if written else None),
        "all_sections_written": rel(max(written) if written else None),
        "verify_started": rel(first(events.VERIFY_STARTED)),
        "verify_done": rel(first(events.VERIFY_DONE)),
        "total_after_approval": rel(done),
    }


def coverage_judge() -> Any:
    """`ask(prompt) -> text` using the small Groq model (keeps the big model's quota for research)."""
    from app.config import Settings
    from app.llm.provider import get_chat_model, is_configured

    settings = Settings()
    if is_configured("groq", settings):
        model = get_chat_model("groq", cfg=settings.model_copy(update={"groq_model": "openai/gpt-oss-20b"}))
    else:
        model = get_chat_model("gemini", cfg=settings)
    return lambda prompt: model.invoke(prompt).text


def run_topic(
    topic_id: str, topic: str, aspects: list[str], coverage: bool, model: str = "", review_seconds: float = 0.0
) -> dict[str, Any]:
    from app.agents.research.config import ResearchConfig
    from app.agents.research.evaluate import run_research_sync

    sink, counter = TimedSink(), HttpCounter()
    previous = events.set_sink(sink)
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).addHandler(counter)
        logging.getLogger(name).setLevel(logging.INFO)
    try:
        roles = {f"llm_{r}": model for r in ("planner", "writer", "verifier", "cheap")} if model else {}
        config = ResearchConfig.from_env().with_overrides(cache_mode="off", version_tag="baseline", **roles)
        result = run_research_sync(topic, config=config, review_seconds=review_seconds)
    finally:
        events.set_sink(previous)
        for name in ("httpx", "httpcore"):
            logging.getLogger(name).removeHandler(counter)
    report = result.report_json or {}
    quality = measure_report(report) if report else {}
    if report and coverage:
        quality["coverage"] = judge_coverage(report, aspects, ask=coverage_judge())
    metrics = {k: v for k, v in result.state_metrics.items() if not k.startswith("section_")}
    section_seconds = {
        k.split(".", 1)[1]: round(v, 1) for k, v in result.state_metrics.items() if k.startswith("section_seconds.")
    }
    return {
        "topic_id": topic_id,
        "topic": topic,
        "models": model or "from .env",
        "review_seconds": review_seconds,
        "status": result.status,
        "timeline": timeline(sink.events),
        "section_seconds": section_seconds,
        "http": {provider: dict(statuses) for provider, statuses in counter.calls.items()},
        "metrics": metrics,
        "quality": quality,
        "warnings": result.warnings,
        "report": report,  # the full report, so it can be frozen as an evaluation fixture
    }


def markdown(runs: list[dict[str, Any]]) -> str:
    models = runs[0]["models"] if runs else ""
    lines = [
        f"Research baseline, {datetime.now(UTC):%Y-%m-%d %H:%M} UTC, models: {models} (cache off, outline approved "
        f"after {runs[0].get('review_seconds', 0) if runs else 0} s of reading). AI calls = HTTP requests seen to "
        "Groq (Gemini requests are not visible in the HTTP log).",
        "",
    ]
    lines += [
        "| topic | status | outline s | 1st section s | all written s | total s | AI calls | 429s | words | "
        "no-info | sources | domains | repeats | cut-off | supported/claims | coverage |",
        "|" + " --- |" * 16,
    ]
    for r in runs:
        t, q, m = r["timeline"], r["quality"], r["metrics"]
        rate_limited = sum(s.get("429", 0) for p, s in r["http"].items() if p in ("groq", "gemini"))
        ai = sum(sum(s.values()) for p, s in r["http"].items() if p in ("groq", "gemini"))
        v = q.get("verification", {})
        cov = (q.get("coverage") or {}).get("score")
        lines.append(
            f"| {r['topic_id']} | {r['status']} | {t['outline_ready_s']} | {t['first_section_written']} | "
            f"{t['all_sections_written']} | {t['total_after_approval']} | "
            f"{ai} ({int(m.get('llm_calls', 0))} counted) | "
            f"{rate_limited} | {q.get('words_total')} | {q.get('no_info_sections')} | {q.get('sources')} | "
            f"{q.get('domains')} | {len(q.get('repeated_sentences', []))} | "
            f"{len(q.get('cut_off_sentences', []))} | "
            f"{v.get('supported')}/{v.get('claims_total')} | {cov} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--topics", default="t27,t17,t19", help="comma-separated topic ids from eval/topics.json")
    parser.add_argument("--coverage", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--review-seconds", type=float, default=15.0,
                        help="seconds a person spends reading the outline before approving (prefetch works meanwhile)")
    parser.add_argument("--model", default="", help='one "provider/model" for every research role, e.g. '
                        '"gemini/gemini-3.5-flash-lite" (default: the RA_LLM_* roles from .env)')
    args = parser.parse_args(argv)
    topics = {t["id"]: t for t in json.loads((ROOT / "eval" / "topics.json").read_text(encoding="utf-8"))}
    runs = []
    for topic_id in [t.strip() for t in args.topics.split(",") if t.strip()]:
        topic = topics[topic_id]
        print(f"== {topic_id}: {topic['topic']}", flush=True)
        run = run_topic(topic_id, topic["topic"], topic["expected_aspects"], args.coverage, args.model,
                        args.review_seconds)  # fmt: skip
        print(f"   {run['status']} | {run['timeline']} | http {run['http']}", flush=True)
        runs.append(run)
    RESULTS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    (RESULTS / f"research_{stamp}.json").write_text(json.dumps(runs, indent=2, default=str), encoding="utf-8")
    table = markdown(runs)
    (RESULTS / f"research_{stamp}.md").write_text(table, encoding="utf-8")
    print("\n" + table)
    print(f"Saved eval/results/research_{stamp}.json and .md")
    return 0 if all(r["status"].startswith("completed") for r in runs) else 1


if __name__ == "__main__":
    raise SystemExit(main())
