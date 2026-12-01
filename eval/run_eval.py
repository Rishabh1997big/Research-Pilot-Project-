"""E7 (B5 + B4): one evaluation runner: research, report metrics, chat metrics and system metrics per topic.

    uv run python -m eval.run_eval --version v2 --topics t01,t02 --run-name v2-dec --max-llm-calls 800 --resume
    uv run python -m eval.run_eval --version v1 --fake --run-name smoke          # fixture reports, fake models

For each topic, in order (results saved after EVERY topic, in eval/results/<run-name>.json, with the details per
topic in eval/results/<run-name>/<topic_id>.json for the judge check (E8) and the report (E10)):
1. Research: run_research_sync with the version's config (v1 without the self-check, v2 with it). Both versions read
   the SAME frozen searches and pages (cache_mode readonly on eval/cache/research/, filled by E2) through offline
   search and fetch stand-ins, so a cache miss finds nothing instead of going to the web: neither version can fetch
   live. A topic E2 did not freeze is "skipped". (v2's verifier still checks that cited links answer: that is part
   of v2.)
2. Report metrics: measure_report, citation validity (E3), hallucination rate (E4), structure and coverage (E5).
3. Chat metrics: the report goes into a temporary chat knowledge base (eval/chat_eval.py) and that topic's
   qa_set.json questions are asked: refusal recall, wrong refusals, retrieval hit rate, and the four RAGAS numbers (E6).
4. System metrics (B4): total time and time per section, AI calls, tokens, searches, page fetches from state_metrics;
   chat answer latency p50 / p95; judge calls. Cost only from --price-table, otherwise null ("price unknown").

--max-llm-calls caps ALL AI calls of the run (research, chat model, judge). At the cap, or when the AI provider's free
limit stops the judge (JudgeLimitReached), the run saves and exits with code 2 and a message saying how to resume.
--resume skips topics already done (errors and skips are tried again). One failing metric never stops a topic (null
with a reason); one failing topic never stops the run. The same models, temperature and settings are used for v1 and
v2 and written into the run file. --fake runs everything on the fixture reports with fake models in seconds.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eval.config import CACHE_DIR, RESEARCH_CACHE_DIR, RESULTS_DIR, version_config
from eval.judge import Judge, JudgeLimitReached
from eval.results import (
    MetricError,
    RunResult,
    TopicResult,
    done_topics,
    load_or_new,
    now_iso,
    save_run,
    upsert_topic,
    write_atomic,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_REPORTS = ROOT / "eval" / "fixtures" / "reports"
TOPIC_REPORTS = ROOT / "eval" / "fixtures" / "topic_reports"
PER_TOPIC_RESEARCH_CALLS = 150  # the research agent's own default
MIN_CALLS_TO_START_TOPIC = 60  # a topic needs about this many calls at least; below it the run stops cleanly
RESEARCH_FAILURES_TO_STOP = 2  # research failing for this many topics in a row = probably a limit: stop
TEMPERATURE = 0.0


class BudgetExhausted(RuntimeError):
    """The run's --max-llm-calls cap is reached: save and stop; resume later."""


@dataclass
class Budget:
    """One cap for every AI call of the run: research (from state_metrics), chat model and judge."""

    total: int
    research: int = 0
    chat: int = 0
    judge_calls: Callable[[], int] = lambda: 0

    @property
    def used(self) -> int:
        return self.research + self.chat + self.judge_calls()

    def remaining(self) -> int:
        return max(self.total - self.used, 0)


@dataclass
class ResearchOutcome:
    status: str
    report: dict[str, Any] | None
    metrics: dict[str, float]
    warnings: list[str] = field(default_factory=list)
    error: str | None = None


@dataclass
class Stages:
    """Everything that talks to a model or the network, so tests and --fake can swap it."""

    research: Callable[[str, str, int], ResearchOutcome]  # (topic text, topic id, call cap) -> outcome
    judge: Judge
    pages: Callable[[str], Any]  # E3 page finder
    check_url: Callable[[str], str]
    chat: Callable[[dict[str, Any], list[Any]], tuple[list[Any], dict[str, Any]]]  # (report, questions)
    chat_calls: Callable[[], int]
    chat_backend: str
    embeddings: Any
    models: dict[str, str]
    has_pages: Callable[[str], bool]


# ---- one topic ----


def run_topic(topic: Any, version: str, stages: Stages, budget: Budget, qa: list[Any], url_cache: Path,
              details_dir: Path, price_table: dict[str, float] | None) -> TopicResult:  # fmt: skip
    result = TopicResult(topic_id=topic.id, topic=topic.topic, status="done")
    if not stages.has_pages(topic.id):
        result.status = "skipped"
        result.errors.append(MetricError(reason="no frozen pages for this topic (E2 did not save it); not fetched"))
        return result
    if budget.remaining() < MIN_CALLS_TO_START_TOPIC:
        raise BudgetExhausted(f"only {budget.remaining()} AI calls left of {budget.total}")

    research = stages.research(topic.topic, topic.id, min(PER_TOPIC_RESEARCH_CALLS, budget.remaining()))
    budget.research += int(research.metrics.get("llm_calls", 0))
    report = research.report
    if research.error or not report or not report.get("sections"):
        result.status = "error"
        result.errors.append(
            MetricError(reason=research.error or f"no usable report (research status {research.status})")
        )
        system_metrics(result, research.metrics, None, price_table)
        return result
    incomplete = incomplete_sections(report)
    if incomplete:  # a rate or time limit cut the report short: not a fair result for either version; redo it
        result.status = "error"
        result.errors.append(MetricError(reason=f"research incomplete: sections {', '.join(incomplete)} failed or "
                                         "were skipped (a rate or time limit); redone on resume"))  # fmt: skip
        system_metrics(result, research.metrics, None, price_table)
        return result
    result.report_id = report.get("report_id")
    details: dict[str, Any] = {"topic_id": topic.id, "version": version, "research_status": research.status,
                               "research_warnings": research.warnings, "report": report}  # fmt: skip

    judge_before = stages.judge.stats.calls
    report_metrics(result, report, topic, stages, url_cache, details)
    chat_summary = chat_metrics(result, report, topic, stages, budget, qa, details)
    system_metrics(result, research.metrics, chat_summary, price_table)
    # this topic's own judge calls (the E9 runs stored the session's running total here; not comparable per topic)
    result.set_metric("system_metrics", "judge_calls", stages.judge.stats.calls - judge_before)
    details_dir.mkdir(parents=True, exist_ok=True)
    write_atomic(details_dir / f"{topic.id}.json", json.dumps(details, ensure_ascii=False, indent=2, default=str))
    return result


def incomplete_sections(report: dict[str, Any]) -> list[str]:
    """Sections the research agent could not finish (its fixed "could not be written" or "not researched" texts).
    "No reliable information" is a real result and is not counted."""
    from app.agents.research.prompts import FAILED_TEXT, SKIPPED_TEXT

    return [s["section_id"] for s in report.get("sections", [])
            if " ".join(s.get("text", "").split()) in (FAILED_TEXT, SKIPPED_TEXT)]  # fmt: skip


def _guard(result: TopicResult, group: str, names: list[str], step: Callable[[], None]) -> None:
    """Run one metric step; any failure (except a limit stop) makes its metrics null with the reason."""
    try:
        step()
    except (JudgeLimitReached, BudgetExhausted):
        raise
    except Exception as exc:  # noqa: BLE001 - one failing metric never stops the topic
        for name in names:
            result.fail_metric(group, name, f"{type(exc).__name__}: {str(exc)[:200]}")


def _set(result: TopicResult, group: str, name: str, value: Any, reason: str) -> None:
    if value is None:
        result.fail_metric(group, name, reason)
    else:
        result.set_metric(group, name, value)


def report_metrics(result: TopicResult, report: dict[str, Any], topic: Any, stages: Stages, url_cache: Path,
                   details: dict[str, Any]) -> None:  # fmt: skip
    from eval.metrics.citations import UrlChecker, citation_validity
    from eval.metrics.grounding import hallucination_rate
    from eval.metrics.report_metrics import measure_report
    from eval.metrics.structure import coverage_score, structure_score

    g = "report_metrics"

    def free() -> None:
        m = measure_report(report)
        for name in ("words_total", "sections", "no_info_sections", "sources", "cited_sources", "domains",
                     "citations_per_100_words"):  # fmt: skip
            result.set_metric(g, name, m[name])
        _set(result, g, "max_domain_share", m["max_domain_share"], "no cited source has a domain")
        for name in ("invalid_citations", "repeated_sentences", "cut_off_sentences"):
            result.set_metric(g, name, len(m[name]))

    def citations() -> None:
        cv = citation_validity(report, stages.pages, stages.judge, check=UrlChecker(stages.check_url, url_cache))
        details["citations"] = cv.model_dump()
        _set(result, g, "citation_validity", cv.score, "no citation could be judged")
        _set(result, g, "citation_validity_checked", cv.score_checked, "no citation could be fully checked")
        result.set_metric(g, "citations", cv.counts["citations"])
        for name in ("blocked", "no_page", "error"):
            result.set_metric(g, f"citations_{name}", cv.counts[name])

    def grounding() -> None:
        hr = hallucination_rate(report, stages.pages, stages.judge)
        details["grounding"] = hr.model_dump()
        _set(result, g, "hallucination_rate", hr.rate, "no claim could be judged")
        result.set_metric(g, "claims", hr.counts["claims"])
        for name in ("partly", "unsupported", "uncited"):
            result.set_metric(g, f"claims_{name}", hr.counts[name])

    def structure() -> None:
        st = structure_score(report, stages.judge)
        details["structure"] = st.model_dump()
        _set(result, g, "structure_mean", st.mean, st.error or "no structure score")
        for criterion, score in st.scores.items():
            _set(result, g, f"structure_{criterion}", score, st.error or "no structure score")

    def coverage() -> None:
        cov = coverage_score(report, list(topic.expected_aspects), stages.judge)
        details["coverage"] = cov.model_dump()
        _set(result, g, "coverage", cov.score, cov.error or "no coverage score")

    _guard(result, g, ["words_total"], free)
    _guard(result, g, ["citation_validity", "citation_validity_checked"], citations)
    _guard(result, g, ["hallucination_rate"], grounding)
    _guard(result, g, ["structure_mean"], structure)
    _guard(result, g, ["coverage"], coverage)


def chat_metrics(result: TopicResult, report: dict[str, Any], topic: Any, stages: Stages, budget: Budget,
                 qa: list[Any], details: dict[str, Any]) -> dict[str, Any] | None:  # fmt: skip
    from eval.chat_eval import topic_questions
    from eval.metrics.chatbot_metrics import METRICS, chat_quality, references_from_qa

    g = "chatbot_metrics"
    questions = topic_questions(qa, topic.id)
    summary: dict[str, Any] | None = None

    def ask() -> None:
        nonlocal summary
        before = stages.chat_calls()
        outcomes, summary = stages.chat(report, questions)
        budget.chat += stages.chat_calls() - before
        details["chat_outcomes"] = [o.__dict__ for o in outcomes]
        result.set_metric(g, "questions", summary["questions"])
        result.set_metric(g, "chat_errors", summary["errors"])
        for name in ("refusal_recall", "wrong_refusal_rate", "retrieval_hit_rate"):
            _set(result, g, name, summary[name], "no question of that kind was answered")
        refs = references_from_qa(q for q in qa if q.topic_id == topic.id)
        quality = chat_quality(outcomes, refs, stages.judge, embeddings=stages.embeddings, backend=stages.chat_backend)
        details["chat_quality"] = quality.model_dump()
        for metric in METRICS:
            _set(result, g, metric, quality.averages[metric], f"{stages.chat_backend} scored no question for {metric}")

    _guard(result, g, ["questions"], ask)
    return summary


def system_metrics(result: TopicResult, metrics: dict[str, float], chat: dict[str, Any] | None,
                   price_table: dict[str, float] | None) -> None:  # fmt: skip
    from app.agents.research.evaluate import estimate_cost

    g = "system_metrics"
    for name in ("latency_s", "llm_calls", "input_tokens", "output_tokens", "searches", "fetches", "pages_ok"):
        _set(result, g, name, metrics.get(name), "not reported by the research run")
    for name in ("frozen_search_nearest", "frozen_search_unmatched"):
        if name in metrics:
            result.set_metric(g, name, metrics[name])
    for key, value in metrics.items():
        if key.startswith("section_seconds."):
            result.set_metric(g, f"seconds_{key.split('.', 1)[1]}", value)  # time per step (per section)
    cost = estimate_cost(metrics, price_table)
    _set(result, g, "cost", cost, "price unknown" if not price_table else "the price table could not be read")
    latency = (chat or {}).get("latency_ms") or {}
    _set(result, g, "chat_latency_p50_ms", latency.get("p50"), "no chat question was asked")
    _set(result, g, "chat_latency_p95_ms", latency.get("p95"), "no chat question was asked")


def summarize_run(run: RunResult) -> dict[str, float | int | None]:
    """The mean of every metric over the finished topics (None when no topic has a value), plus topic counts."""
    summary: dict[str, float | int | None] = {
        "topics_done": sum(t.status == "done" for t in run.topics),
        "topics_error": sum(t.status == "error" for t in run.topics),
        "topics_skipped": sum(t.status == "skipped" for t in run.topics),
    }
    done = [t for t in run.topics if t.status == "done"]
    for group in ("report_metrics", "chatbot_metrics", "system_metrics"):
        names = sorted({n for t in done for n in getattr(t, group)})
        for name in names:
            values = [getattr(t, group)[name] for t in done if getattr(t, group).get(name) is not None]
            summary[f"{group}.{name}"] = round(sum(values) / len(values), 4) if values else None
    return summary


# ---- the stages: real and fake ----

QUERY_WORD = re.compile(r"[a-z0-9]+")
QUERY_STOPWORDS = frozenset(
    "a an and are as at by for from how in into is it its of on or the their this to vs versus what when which who "
    "why with".split()
)
MIN_QUERY_SIMILARITY = 0.2  # Jaccard of content words between a new query and the nearest frozen query
MIN_SHARED_WORDS = 2


def query_words(query: str) -> frozenset[str]:
    return frozenset(w for w in QUERY_WORD.findall(query.lower()) if w not in QUERY_STOPWORDS)


class FrozenSearch:
    """Offline search over the frozen E2 searches only, for both versions alike.

    The research agent first looks a query up in the frozen cache by its exact text (search_many does that before
    calling a provider). Only on a miss is this provider asked: it answers with the hits of the MOST SIMILAR frozen
    query when that query shares enough words (Jaccard >= MIN_QUERY_SIMILARITY and at least MIN_SHARED_WORDS content
    words), otherwise with nothing. A model that phrases its queries differently from the one that froze the cache
    (E2 wrote them with Gemini) still reads the same frozen material, and nothing is ever fetched from the web.
    Deterministic: ties go to the alphabetically first frozen query. Counts are kept for the run file."""

    def __init__(self, cache_dir: Path, name: str) -> None:
        self.name = name
        self.entries: list[tuple[frozenset[str], str, bool, list[dict[str, Any]]]] = []
        for path in sorted(Path(cache_dir).glob("*.json")):
            try:
                entry = json.loads(path.read_text(encoding="utf-8"))
                _, provider_name, recent, _, query = entry["key"].split("|", 4)
            except (OSError, ValueError, KeyError):
                continue
            if provider_name == name and isinstance(entry.get("value"), list):
                self.entries.append((query_words(query), query, recent == "1", entry["value"]))
        self.entries.sort(key=lambda e: e[1])
        self.nearest = 0
        self.unmatched = 0

    def match(self, query: str, recent: bool = False) -> int | None:
        """The index of the frozen search whose hits answer `query`, or None. Every frozen search counts (more than
        half were stored as "recent" news searches); on equal similarity the one with the same recent flag wins."""
        words = query_words(query)
        best, best_key = None, (0.0, False)
        for index, (frozen_words, _, frozen_recent, _) in enumerate(self.entries):
            shared = len(words & frozen_words)
            score = shared / len(words | frozen_words) if words else 0.0
            key = (score, frozen_recent == recent)
            if shared >= MIN_SHARED_WORDS and score >= MIN_QUERY_SIMILARITY and key > best_key:
                best, best_key = index, key
        return best

    def search(self, query: str, max_results: int, recent: bool = False) -> list:
        from app.agents.research.schemas import SearchHit

        index = self.match(query, recent)
        if index is None:
            self.unmatched += 1
            return []
        self.nearest += 1
        return [SearchHit.model_validate(h) for h in self.entries[index][3][:max_results]]


def research_overrides(version: str, cap: int, rpm: int) -> dict[str, Any]:
    """The research settings for a version: v1 and v2 differ ONLY in verify_enabled and version_tag; both read the
    same frozen cache read-only, never deliver to the chat's knowledge base and never write into data/."""
    return {
        **version_config(version, cache_mode="readonly", cache_dir=RESEARCH_CACHE_DIR),
        "kb_mode": "off",
        "max_llm_calls": cap,
        "llm_rpm": rpm,
        # paced research (Groq's free 8,000 tokens a minute) takes 15-20 minutes; the agent's 600 s default would cut
        # sections short ("not researched because the time limit was reached"), unfairly lowering the scores
        "max_run_seconds": 3600,
        # one AI call at a time: the agent's throttle refuses a call that would wait over 60 s, so at a slow pace
        # three sections (or three verifier workers) in parallel fail the third. Speed only; the content is the same.
        "section_concurrency": 1,
        "prefetch_during_outline": False,
        "checkpoint_db": CACHE_DIR / "eval_runs" / "checkpoints.sqlite",
        "runs_db": CACHE_DIR / "eval_runs" / "runs.sqlite",
    }


class PinnedModel:
    """One provider's model with no fallback, for the research agent: v1 and v2 must be written by the SAME model,
    so a free-limit failure fails the topic (retried on resume) instead of quietly switching provider. Keeps the
    provider's own structured-output method (Groq: strict JSON schema)."""

    def __init__(self, chat: Any, provider_name: str) -> None:
        self.chat = chat
        self.provider_name = provider_name

    def invoke(self, *args: Any, **kwargs: Any) -> Any:
        return self.chat.invoke(*args, **kwargs)

    def with_structured_output(self, schema: Any) -> Any:
        from app.llm import provider

        return provider.structured_output(self.chat, self.provider_name, schema)


def pinned_research_factory(spec: str | None) -> tuple[Callable[[str], Any], str]:
    """(factory for every research role, "provider/model"): ONE model for all roles, no fallback. Default: the app's
    active provider's model."""
    from app.config import settings
    from app.llm import provider

    if spec:
        name, model = provider.parse_model_spec(spec, "--research-model")
        cfg = provider.with_model(name, model, settings)
    else:
        name, cfg = provider.active_provider(settings), settings
    pinned = PinnedModel(provider.get_chat_model(name, temperature=TEMPERATURE, cfg=cfg), name)
    return (lambda role: pinned), provider.model_key_for(name, cfg)


def real_stages(version: str, judge: Judge, rpm: int, backend: str | None, research_model: str | None = None,
                research_rpm: int | None = None) -> Stages:  # fmt: skip
    from app.agents.research.config import ResearchConfig
    from app.agents.research.evaluate import run_research_sync
    from app.agents.research.schemas import PageResult
    from eval.chat_eval import ask_report, make_components
    from eval.chatbot_runner import CallCap
    from eval.metrics.citations import default_check, page_finder

    search_name = frozen_search_provider_name()
    frozen_search = FrozenSearch(RESEARCH_CACHE_DIR / "search", search_name)

    class OfflineFetcher:
        def fetch(self, url: str) -> PageResult:
            return PageResult(url=url, final_url=url, status="http_error", reason="not in the frozen page cache")

    base = ResearchConfig.from_env()
    manifest = json.loads((TOPIC_REPORTS / "_manifest.json").read_text(encoding="utf-8"))
    frozen = {tid for tid, entry in manifest.get("topics", {}).items() if entry.get("saved")}
    factory, research_name = pinned_research_factory(research_model)

    def research(topic: str, topic_id: str, cap: int) -> ResearchOutcome:
        overrides = research_overrides(version, cap, research_rpm or rpm)
        nearest, unmatched = frozen_search.nearest, frozen_search.unmatched
        try:
            r = run_research_sync(topic, overrides, config=base, search=frozen_search, fetcher=OfflineFetcher(),
                                  llm_factory=factory)  # fmt: skip
        except Exception as exc:  # noqa: BLE001 - one failing topic never stops the run
            return ResearchOutcome("error", None, {}, error=f"{type(exc).__name__}: {str(exc)[:200]}")
        metrics = dict(r.state_metrics)
        # "searches" counts exact-cache misses; of those, how many the nearest frozen query answered
        metrics["frozen_search_nearest"] = float(frozen_search.nearest - nearest)
        metrics["frozen_search_unmatched"] = float(frozen_search.unmatched - unmatched)
        ok = r.status in ("completed", "completed_with_warnings")
        return ResearchOutcome(r.status, r.report_json if ok else None, metrics, r.warnings[:20])

    from app.chatbot import deps

    inner = getattr(deps.shared_components().engine, "llm", None)
    if inner is None:
        raise RuntimeError("No real chat model is configured (set the keys in .env)")
    chat_llm = CallCap(inner=inner, limit=10**9, min_interval=60 / rpm if rpm > 0 else 0.0)
    components = make_components(chat_llm)
    chat_backend = backend or ("ragas" if _ragas_installed() else "judge")
    return Stages(
        research=research, judge=judge, pages=page_finder(RESEARCH_CACHE_DIR / "pages"), check_url=default_check(),
        chat=lambda report, questions: ask_report(report, questions, components),
        chat_calls=lambda: chat_llm.calls, chat_backend=chat_backend, embeddings=components.embedder,
        models={"judge": judge.model_name, "research": f"{research_name} (all roles, no fallback)",
                "chat": f"{_model_name(inner)} (no fallback)",
                "search": search_name, "temperature": str(TEMPERATURE)},
        has_pages=lambda topic_id: topic_id in frozen,
    )  # fmt: skip


def fake_stages(judge_cache: Path) -> Stages:
    from eval.chatbot_runner import Outcome
    from eval.metrics.citations import PageText

    reports = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(FIXTURE_REPORTS.glob("*.json"))]
    count = {"chat": 0}

    def research(topic: str, topic_id: str, cap: int) -> ResearchOutcome:
        report = json.loads(json.dumps(reports[int(topic_id[1:]) % len(reports)]))
        report["report_id"] = f"fake-{topic_id}"
        metrics = {"latency_s": 1.5, "llm_calls": 3.0, "input_tokens": 900.0, "output_tokens": 300.0,
                   "searches": 4.0, "fetches": 6.0, "pages_ok": 5.0, "section_seconds.s1": 0.5}  # fmt: skip
        return ResearchOutcome("completed", report, metrics)

    def chat(report: dict[str, Any], questions: list[Any]) -> tuple[list[Any], dict[str, Any]]:
        from eval.chatbot_runner import summarize

        texts = {s["section_id"]: s["text"] for s in report["sections"]}
        outcomes = []
        for q in questions:
            count["chat"] += 1
            refuse = q.must_refuse
            context = [texts[s] for s in q.expected_sections if s in texts] or list(texts.values())[:1]
            outcomes.append(Outcome(
                id=q.id, type=q.type, question=q.question,
                answer="This is not in the report." if refuse else context[0].split(". ")[0] + ".",
                refused=refuse, source_sections=list(q.expected_sections), contexts=[] if refuse else context,
                hit=None if refuse else True, facts_in_context=None, facts_in_answer=None, latency_ms=12.0,
                must_refuse=refuse, searched=not refuse,
            ))  # fmt: skip
        return outcomes, summarize(outcomes)

    judge = Judge(llm=FakeJudgeModel(), model_name="fake/judge", cache_dir=judge_cache, calls_per_minute=0,
                  max_calls=10**9)  # fmt: skip
    return Stages(
        research=research, judge=judge, pages=lambda url: PageText(f"Fake page text for {url}.", "research_cache"),
        check_url=lambda url: "ok", chat=chat, chat_calls=lambda: count["chat"], chat_backend="judge",
        embeddings=None, models={"judge": "fake/judge", "research": "fake", "chat": "fake", "search": "fake",
                                 "temperature": str(TEMPERATURE)},
        has_pages=lambda topic_id: True,
    )  # fmt: skip


class FakeJudgeModel:
    """Valid answers for every judge prompt kind, recognised by the prompt text (fixed, for --fake and tests)."""

    def invoke(self, messages, config=None, **kwargs):
        from langchain_core.messages import AIMessage

        prompt = str(messages[0].content)
        if "grade the structure" in prompt:
            reply = {c: {"score": 4, "reason": "fake"} for c in
                     ("logical_order", "clarity", "no_repetition", "section_focus")}  # fmt: skip
        elif "covers the aspects" in prompt:
            block = prompt.split("Aspects:\n<<<DATA\n", 1)[1].split("\nDATA>>>", 1)[0]
            aspects = [line[2:] for line in block.splitlines() if line.startswith("- ")]
            reply = {"aspects": [{"aspect": a, "covered": i % 2 == 0, "evidence": "fake"}
                                 for i, a in enumerate(aspects)]}  # fmt: skip
        elif "grade one answer from a chatbot" in prompt:
            reply = {"answer_statements": [{"statement": "x", "supported": True}], "excerpt_relevant": [True],
                     "reference_statements": [{"statement": "y", "in_excerpts": True}], "relevancy": 4}  # fmt: skip
        elif "Claim:" in prompt:
            reply = {"verdict": "supported", "reason": "fake"}
        else:
            reply = {"verdict": "yes", "reason": "fake"}
        return AIMessage(content=json.dumps(reply))


def frozen_search_provider_name() -> str:
    """The search provider name in the frozen cache's keys (search|<name>|...), so offline lookups hit them."""
    from collections import Counter

    names = Counter()
    for path in (RESEARCH_CACHE_DIR / "search").glob("*.json"):
        try:
            names[json.loads(path.read_text(encoding="utf-8"))["key"].split("|")[1]] += 1
        except (OSError, ValueError, KeyError, IndexError):
            continue
    if not names:
        raise RuntimeError(f"No frozen searches in {RESEARCH_CACHE_DIR / 'search'}: run freeze_topic_reports.py")
    return names.most_common(1)[0][0]


def _ragas_installed() -> bool:
    try:
        import ragas  # noqa: F401
    except ImportError:
        return False
    return True


def _model_name(model: Any) -> str:
    from app.llm import provider

    return provider.model_key(model)


# ---- the command ----


def main(argv: list[str] | None = None, stages: Stages | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m eval.run_eval", description=__doc__.splitlines()[0])
    parser.add_argument("--version", choices=("v1", "v2"), required=True)
    parser.add_argument("--topics", help="comma-separated topic ids (default: every topic)")
    parser.add_argument("--run-name", required=True, help="the results file name (letters, digits, . _ -)")
    parser.add_argument("--max-llm-calls", type=int, default=800, help="cap on ALL AI calls of this session")
    parser.add_argument("--resume", action="store_true", help="continue a saved run; finished topics are skipped")
    parser.add_argument("--fake", action="store_true", help="fixture reports and fake models (no network, seconds)")
    parser.add_argument("--rpm", type=int, default=10, help="AI calls per minute at most (research, chat, judge)")
    parser.add_argument("--backend", choices=("ragas", "judge"),
                        help="chat-quality backend (default: ragas if installed)")  # fmt: skip
    parser.add_argument("--price-table", type=Path, help="JSON price table; without it cost is null (price unknown)")
    parser.add_argument("--research-model", help='"provider/model" for every research role, no fallback '
                        "(default: the app's active provider's model); use the same for v1 and v2")  # fmt: skip
    parser.add_argument("--research-rpm", type=int, help="research AI calls per minute (default: --rpm). Groq's free "
                        "tier allows 8,000 tokens a minute, about 2 research calls")  # fmt: skip
    parser.add_argument("--results-dir", type=Path, default=RESULTS_DIR)
    parser.add_argument("--cache-dir", type=Path, default=CACHE_DIR, help="judge and URL caches (default eval/cache)")
    args = parser.parse_args(argv)

    from eval.chat_eval import prepare_env
    from eval.datasets import load_qa_set, load_topics

    prepare_env()
    topics = load_topics()
    if args.topics:
        wanted = [t.strip() for t in args.topics.split(",") if t.strip()]
        unknown = sorted(set(wanted) - {t.id for t in topics})
        if unknown:
            parser.error(f"unknown topic ids: {', '.join(unknown)}")
        topics = [t for t in topics if t.id in wanted]
    qa = load_qa_set(require_answers=True)
    price_table = json.loads(args.price_table.read_text(encoding="utf-8")) if args.price_table else None

    if stages is None:
        if args.fake:
            stages = fake_stages(args.cache_dir / "judge-fake")
        else:
            judge = Judge.from_provider(calls_per_minute=args.rpm, max_calls=args.max_llm_calls)
            stages = real_stages(args.version, judge, args.rpm, args.backend, args.research_model, args.research_rpm)
    from eval.prompts import prompt_versions

    config = {**version_config(args.version, cache_mode="readonly", cache_dir="eval/cache/research"),
              "fake": args.fake, "chat_backend": stages.chat_backend, "temperature": TEMPERATURE,
              "offline_research": True, "max_llm_calls_per_session": args.max_llm_calls}  # fmt: skip
    path = args.results_dir / f"{args.run_name}.json"
    if path.exists() and not args.resume:
        parser.error(f"{path} exists: add --resume to continue it, or choose another --run-name")
    run = load_or_new(args.run_name, version_tag=args.version, config=config, models=stages.models,
                      prompt_versions=prompt_versions(), results_dir=args.results_dir)  # fmt: skip
    done = done_topics(run)
    budget = Budget(total=args.max_llm_calls, judge_calls=lambda: stages.judge.stats.calls)
    url_cache = args.cache_dir / ("urls-fake" if args.fake else "urls")
    details_dir = args.results_dir / args.run_name
    print(f"Run {args.run_name} ({args.version}), {len(topics)} topics, cap {args.max_llm_calls} AI calls; "
          f"{len(done)} already done")  # fmt: skip

    status = 0
    research_failures = 0
    for topic in topics:
        if topic.id in done:
            print(f"{topic.id}: done before, skipped")
            continue
        started = time.perf_counter()
        try:
            result = run_topic(topic, args.version, stages, budget, qa, url_cache, details_dir, price_table)
        except (JudgeLimitReached, BudgetExhausted) as exc:
            status = 2
            print(f"\nStopped at {topic.id}: {exc}.\nResume with: uv run python -m eval.run_eval --version "
                  f"{args.version} --run-name {args.run_name} --resume"
                  f"{' --topics ' + args.topics if args.topics else ''} --max-llm-calls N")  # fmt: skip
            break
        upsert_topic(run, result)
        run.summary = summarize_run(run)
        save_run(run, args.results_dir)  # after EVERY topic
        print(f"{topic.id}: {result.status} in {time.perf_counter() - started:.0f}s; AI calls used {budget.used}"
              + (f" ({result.errors[0].reason})" if result.status != "done" and result.errors else ""))
        research_failures = research_failures + 1 if result.status == "error" else 0
        if research_failures >= RESEARCH_FAILURES_TO_STOP:
            status = 2
            print(f"\nStopped: {research_failures} topics failed in a row (probably a free limit). Resume later "
                  "with --resume.")  # fmt: skip
            break
    run.summary = summarize_run(run)
    if status == 0:  # every chosen topic was attempted in this or an earlier session
        run.finished_at = now_iso()
    save_run(run, args.results_dir)
    print(f"Saved {path} | AI calls this session: {budget.used} | judge {stages.judge.stats.as_dict()}")
    return status


if __name__ == "__main__":
    sys.exit(main())
