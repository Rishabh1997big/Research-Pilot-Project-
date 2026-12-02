"""E7 (B5, B4): one evaluation runner for version 1 (no self-check) and version 2 (with it).

    uv run python -m eval.run_eval --version v2 --topics t01,t03 --run-name v2-2026-11-30 --max-llm-calls 300 --resume
    uv run python -m eval.run_eval --version v1 --topics t01,t03 --run-name v1-2026-11-30 --max-llm-calls 300 --resume
    uv run python -m eval.run_eval --version v2 --topics t01 --run-name plumbing --fake       # seconds, no AI, no keys
    uv run python scripts/compare_runs.py v1-2026-11-30 v2-2026-11-30

For each topic, in order: (1) research with run_research_sync and the version's settings: both versions read ONLY the
pages and searches saved in eval/cache/research (cache mode "frozen", filled by E2's freeze: a page or search that is
not saved is a miss, never read live), with the same models and temperature, and with no switch to a spare AI
provider (LLM_SPARE off): one model answers every call, and the run file's "models" names it. A failing AI call then
stops the run for a resume instead of being answered by another model. --allow-spare and --live-pages bring back the
switch and live page fetches for the judge (not for comparisons); (2) report metrics: the free counts, citation
validity (E3), hallucination rate (E4), structure and coverage (E5); (3) chat metrics: the topic's questions
through the real report chat (refusal recall, wrong refusals, retrieval hit rate) and chat quality (E6); (4) system
metrics: time, AI calls, tokens, searches, fetches, chat latency; cost only from a price table you pass (--prices),
otherwise null ("price unknown"), never guessed.
The run file (eval/results/runs/<run-name>.json) is saved after EVERY topic.

--resume skips finished topics and retries errors. A free-limit stop (the judge's cap or its AI being down, the
research agent's AI being down, or the research budget --max-llm-calls) saves and exits with code 2 and a message
saying how to resume. One failing metric never stops a topic (null with a reason); one failing topic never stops the
run. A topic whose research finds no saved pages is "skipped", never researched live by one version only. --fake
replaces the research with the topic's frozen report and every AI with a stand-in: it checks the whole pipeline in
seconds; its numbers mean nothing.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eval.config import RUNS_DIR, version_config
from eval.results import RunResult, TopicResult, done_topics, load_or_new, save_run

RESEARCH_CALL_ESTIMATE = 20  # AI calls one research run takes (measured: 17-18)

__all__ = ["Research", "Tools", "evaluate_topic", "main", "research_models", "run"]


@dataclass
class Research:
    report: dict[str, Any] | None
    status: str
    metrics: dict[str, float] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


@dataclass
class Tools:
    research: Callable[[str, str, str], Research]  # (topic_id, topic, version) -> Research
    judge: Any  # eval.judge.Judge
    pages: Any  # eval.pages.PageTexts
    check: Callable[[str], str]  # link check
    ask: Callable[[dict, list], list[dict]]  # (report, questions) -> chat outcomes (eval.chat_eval.ask_report)
    aspects: dict[str, list[str]]
    questions: Callable[[str], tuple[list, dict]]  # topic_id -> (questions, references)
    prices: dict[str, float] | None = None  # "provider/model" -> USD per 1,000 tokens
    research_calls: int = 0


class BudgetReached(RuntimeError):
    pass


class ResearchFailed(RuntimeError):
    """The research run ended as "failed": on the free tiers almost always a rate limit, so the run stops and the topic
    is done again on resume (for both versions alike), instead of becoming an error for one version only."""


def evaluate_topic(topic_id: str, topic: str, version: str, tools: Tools) -> TopicResult:
    from eval.chatbot_runner import Outcome, summarize
    from eval.metrics.chatbot_metrics import chat_quality, samples_from
    from eval.metrics.citations import citation_validity
    from eval.metrics.grounding import hallucination_rate
    from eval.metrics.report_metrics import measure_report
    from eval.metrics.structure import coverage, structure_score

    started = time.perf_counter()
    research = tools.research(topic_id, topic, version)
    tools.research_calls += int(research.metrics.get("llm_calls", 0))
    report = research.report
    if research.status == "failed":  # on the free tiers this is nearly always "no AI right now": retry, never one-sided
        raise ResearchFailed(f"the research run failed (often a rate limit; {research.warnings[:2]})")
    if report is None or research.status not in ("completed", "completed_with_warnings"):
        return TopicResult(topic_id=topic_id, topic=topic, status="error",
                           errors=[f"research: the run ended as {research.status}"])  # fmt: skip
    if not report.get("sources"):
        return TopicResult(topic_id=topic_id, topic=topic, status="skipped", report_id=report.get("report_id"),
                           errors=["research: no saved pages for this topic (nothing to compare on)"])  # fmt: skip
    errors: list[str] = []
    rm: dict[str, Any] = {}
    cm: dict[str, Any] = {}
    sm: dict[str, Any] = {}
    details: dict[str, Any] = {}

    def need(family: str, values: dict[str, Any], name: str, value: Any, reason: str) -> None:
        values[name] = value
        if value is None:
            errors.append(f"{family}.{name}: {reason}")

    counts = measure_report(report)
    rm.update(words_total=counts["words_total"], sections=counts["sections"], empty_sections=counts["no_info_sections"],
              sources=counts["sources"], domains=counts["domains"], invalid_citations=len(counts["invalid_citations"]),
              repeated_sentences=len(counts["repeated_sentences"]))  # fmt: skip
    need("report_metrics", rm, "max_domain_share", counts["max_domain_share"], "no cited sources")
    cites = _safe(lambda: citation_validity(report, tools.judge, tools.pages, tools.check), errors, "citation_validity")
    if cites is not None:
        need("report_metrics", rm, "citation_validity", cites["score"], "no citations")
        need(
            "report_metrics",
            rm,
            "citation_validity_checkable",
            cites["score_checkable"],
            "no citation could be checked",
        )
        details["citations"] = {k: v for k, v in cites.items() if k != "rows"} | {"failed": [
            r for r in cites["rows"] if r["status"] == "fail"][:20]}  # fmt: skip
        grounding = hallucination_rate(report, cites)
        need("report_metrics", rm, "hallucination_rate", grounding["rate"], "no claim could be judged")
        details["grounding"] = grounding
    else:
        for name in ("citation_validity", "citation_validity_checkable", "hallucination_rate"):
            rm[name] = None
            errors.append(f"report_metrics.{name}: the citation step failed")
    structure = _safe(lambda: structure_score(report, tools.judge), errors, "structure")
    need("report_metrics", rm, "structure", (structure or {}).get("mean"), (structure or {}).get("error", "failed"))
    if structure and structure.get("mean") is not None:
        details["structure"] = structure
    cover = _safe(lambda: coverage(report, tools.aspects.get(topic_id, []), tools.judge), errors, "coverage")
    need("report_metrics", rm, "coverage", (cover or {}).get("score"), (cover or {}).get("error", "failed"))
    details["coverage"] = cover

    questions, references = tools.questions(topic_id)
    if questions:
        outcomes = tools.ask(report, questions)
        summary = summarize([Outcome(**o) for o in outcomes])
        for name in ("refusal_recall", "wrong_refusal_rate", "retrieval_hit_rate"):
            need("chatbot_metrics", cm, name, summary.get(name), "no question of that kind")
        latency = summary.get("latency_ms") or {}
        sm["chat_p50_ms"], sm["chat_p95_ms"] = latency.get("p50"), latency.get("p95")
        for name in ("chat_p50_ms", "chat_p95_ms"):
            if sm[name] is None:
                errors.append(f"system_metrics.{name}: no question answered")
        quality = chat_quality(samples_from(outcomes, references), judge=tools.judge)
        for name, value in quality["overall"].items():
            if name != "questions":
                need("chatbot_metrics", cm, name, value, "no answered question could be scored")
        details["chat"] = {"answers": [{k: o[k] for k in ("id", "question", "answer", "refused")} for o in outcomes],
                           "quality": quality["questions"]}  # fmt: skip
    m = research.metrics
    system_keys = {"research_seconds": "latency_s", "llm_calls": "llm_calls", "input_tokens": "input_tokens",
                   "output_tokens": "output_tokens", "searches": "searches", "fetches": "fetches"}  # fmt: skip
    for name, key in system_keys.items():
        need("system_metrics", sm, name, m.get(key), "not reported by the research run")
    tokens = (m.get("input_tokens") or 0) + (m.get("output_tokens") or 0)
    price = (tools.prices or {}).get("research")
    need("system_metrics", sm, "research_cost_usd", round(tokens / 1000 * price, 4) if price else None, "price unknown")
    sm["eval_seconds"] = round(time.perf_counter() - started, 1)
    details["report"] = report  # kept, so the metrics can be recomputed later without researching again
    return TopicResult(topic_id=topic_id, topic=topic, status="done", report_id=report.get("report_id"),
                       report_metrics=rm, chatbot_metrics=cm, system_metrics=sm, errors=errors,
                       details=details)  # fmt: skip


def _safe(step: Callable[[], Any], errors: list[str], name: str) -> Any:
    from eval.judge import JudgeStop

    try:
        return step()
    except JudgeStop:
        raise
    except Exception as exc:  # one failing metric never stops the topic
        errors.append(f"details.{name}: failed ({type(exc).__name__})")
        return None


def run(
    run_name: str,
    version: str,
    topics: list[tuple[str, str]],
    tools: Tools,
    *,
    max_research_calls: int | None = None,
    config: dict[str, Any] | None = None,
    models: dict[str, str] | None = None,
    directory: Path = RUNS_DIR,
    on_topic: Callable[[TopicResult], None] | None = None,
) -> tuple[RunResult, str | None]:
    """Evaluate the topics not finished yet. Returns the run and why it stopped early (None when it finished)."""
    from app.agents.research.errors import LLMUnavailable
    from eval.judge import JudgeStop

    result = load_or_new(run_name, version_tag=version, config=config, models=models, directory=directory)
    finished = done_topics(result)
    for topic_id, topic in topics:
        if topic_id in finished:
            continue
        if max_research_calls is not None and tools.research_calls + RESEARCH_CALL_ESTIMATE > max_research_calls:
            save_run(result, directory)
            return result, f"the research budget of {max_research_calls} AI calls is used up"
        try:
            outcome = evaluate_topic(topic_id, topic, version, tools)
        except JudgeStop as stop:
            save_run(result, directory)
            return result, str(stop)
        except LLMUnavailable:  # no AI for the research right now: stop and resume, never a one-sided error
            save_run(result, directory)
            return result, "the research agent's AI model is down or rate limited; resume the run later"
        except ResearchFailed as failed:
            save_run(result, directory)
            return result, str(failed)
        except Exception as exc:  # one failing topic never stops the run
            outcome = TopicResult(topic_id=topic_id, topic=topic, status="error",
                                  errors=[f"topic: failed ({type(exc).__name__})"])  # fmt: skip
        result.upsert(outcome)
        save_run(result, directory)
        if on_topic:
            on_topic(outcome)
    result.finished_at = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    save_run(result, directory)
    return result, None


# ---- the command ----


def _real_research(topic_id: str, topic: str, version: str) -> Research:
    from app.agents.research.evaluate import run_research_sync

    result = run_research_sync(topic, version_config(version))
    return Research(result.report_json, result.status, dict(result.state_metrics), list(result.warnings))


def research_models() -> dict[str, str]:
    """The model of the research: "research" is the default model; a role with its own model (RA_LLM_*) is listed
    as "research.<role>". With the spare provider off these are the only models that answered."""
    from app.agents.research.config import ResearchConfig
    from app.agents.research.llm import ROLES, role_spec
    from app.llm import provider

    config = ResearchConfig.from_env()
    models = {"research": provider.model_key_for(provider.active_provider())}
    for role in ROLES:
        spec = role_spec(role, config)
        if spec is not None:
            models[f"research.{role}"] = f"{spec[0]}/{spec[1]}"
    return models


def _frozen_research(topic_id: str, topic: str, version: str) -> Research:
    from eval.datasets import frozen_report

    report = frozen_report(topic_id)
    return Research(report, "completed" if report else "failed", {"llm_calls": 0, "latency_s": 0.0})


def _asker(components: Any) -> Callable[[dict, list], list[dict]]:
    from eval.chat_eval import ask_report

    return lambda report, questions: ask_report(report, questions, components)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", choices=("v1", "v2"), required=True)
    parser.add_argument("--topics", required=True, help="comma-separated topic ids from eval/topics.json")
    parser.add_argument("--run-name", required=True)
    parser.add_argument("--max-llm-calls", type=int, default=300, help="research AI calls this session, at most")
    parser.add_argument("--max-judge-calls", type=int, default=300)
    parser.add_argument("--resume", action="store_true", help="carry on a saved run (otherwise the name must be new)")
    parser.add_argument("--fake", action="store_true", help="frozen reports and stand-in AIs: checks the plumbing")
    parser.add_argument("--prices", type=Path, help='JSON {"research": USD per 1,000 tokens}')
    parser.add_argument("--allow-spare", action="store_true",
                        help="let a failing AI call switch to the other provider (off: one model for every call)")
    parser.add_argument("--live-pages", action="store_true",
                        help="let the judge fetch a cited page that no cache has (off: such a citation is unchecked)")
    args = parser.parse_args(argv)

    os.environ["CHATBOT_DATA_DIR"] = tempfile.mkdtemp(prefix="researchpilot-eval-")
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ.setdefault("GRAPH_ROUTER", "true")
    os.environ.setdefault("GUARDRAIL", "warn")
    from app.llm import provider
    from eval.chat_eval import chat_components, topic_questions
    from eval.chatbot_runner import CallCap, ExtractiveFakeLLM
    from eval.datasets import load_topics
    from eval.fake_models import PlumbingJudge
    from eval.judge import Judge
    from eval.metrics.citations import link_checker
    from eval.pages import PageTexts, live_fetch

    if (RUNS_DIR / f"{args.run_name}.json").exists() and not args.resume:
        print(f"Run {args.run_name!r} exists: pass --resume to carry it on, or choose a new name.")
        return 1
    catalogue = {t.id: t for t in load_topics()}
    wanted = [t.strip() for t in args.topics.split(",") if t.strip()]
    if unknown := [t for t in wanted if t not in catalogue]:
        print(f"Unknown topic ids: {', '.join(unknown)}")
        return 1
    if args.fake:
        tools = Tools(research=_frozen_research, judge=Judge(llm=PlumbingJudge(), model_name="stand-in"),
                      pages=PageTexts(fetch=None), check=lambda url: "ok", aspects={}, questions=topic_questions,
                      ask=_asker(chat_components(ExtractiveFakeLLM())))  # fmt: skip
        models = {"research": "frozen report", "judge": "stand-in", "chat": "extractive stand-in"}
    else:
        from app.config import settings

        # before any model is built: no switch to the other provider, so the model named below answered every call
        settings.llm_spare = args.allow_spare
        tools = Tools(research=_real_research, judge=Judge(max_calls=args.max_judge_calls),
                      pages=PageTexts(fetch=live_fetch if args.live_pages else None),
                      check=link_checker(), questions=topic_questions, aspects={},
                      ask=_asker(chat_components(CallCap(inner=provider.get_llm(temperature=0.0), limit=200,
                                                         min_interval=3.0))))  # fmt: skip
        models = {**research_models(), "judge": tools.judge.model_name,
                  "chat": provider.model_key_for(provider.active_provider())}  # fmt: skip
    tools.aspects = {t.id: list(t.expected_aspects) for t in catalogue.values()}
    if args.prices:
        tools.prices = json.loads(args.prices.read_text(encoding="utf-8"))
    config = {"research": version_config(args.version), "fake": args.fake,
              "spare_provider": bool(args.allow_spare and not args.fake),
              "live_pages": bool(args.live_pages and not args.fake)}  # fmt: skip

    def report(t: TopicResult) -> None:
        rm, cm = t.report_metrics, t.chatbot_metrics
        print(f"{t.topic_id}: {t.status} | citations {rm.get('citation_validity')} | hallucination "
              f"{rm.get('hallucination_rate')} | structure {rm.get('structure')} | coverage {rm.get('coverage')} | "
              f"faithfulness {cm.get('faithfulness')}", flush=True)  # fmt: skip

    result, stopped = run(args.run_name, args.version, [(t, catalogue[t].topic) for t in wanted], tools,
                          max_research_calls=None if args.fake else args.max_llm_calls, config=config, models=models,
                          on_topic=report)  # fmt: skip
    print(f"Judge: {tools.judge.stats.calls} AI calls, {tools.judge.stats.cache_hits} cache hits. "
          f"Research: {tools.research_calls} AI calls.")  # fmt: skip
    print(f"Saved: {RUNS_DIR / (args.run_name + '.json')}")
    if stopped:
        print(f"Stopped early: {stopped}. Resume later with the same command and --resume.")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
