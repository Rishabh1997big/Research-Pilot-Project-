"""E6: chat quality (faithfulness, answer relevancy, context precision and recall) on real reports.

    uv run python scripts/eval_chat_quality.py                                  # stand-ins: checks the plumbing only
    uv run python scripts/eval_chat_quality.py --real-llm --max-calls 200       # real chat model and judge, capped
    uv run python scripts/eval_chat_quality.py --real-llm --backend judge --topics t01,t02 --no-real-reports

Reports: the frozen topic reports from E2 (eval/fixtures/topic_reports/, questions from eval/qa_set.json with their
expected answers) and the 6 real reports in eval/fixtures/real_reports/ (questions with expected facts in
eval/fixtures/questions/). The chat runs as in scripts/eval_report_chat.py, in a temporary data folder.

--max-calls caps the chat model AND the judge (each); RAGAS needs the optional group: uv sync --group eval.
Without --real-llm the chat is the extractive stand-in and the judge a fixed fake: the numbers mean nothing, it only
checks that every piece connects. Results go to eval/results/chat_quality_<time>.json. A judge cap stop saves what is
done and exits with code 2.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.chat_eval import prepare_env  # noqa: E402

prepare_env()

from langchain_core.messages import AIMessage  # noqa: E402

from eval.chat_eval import ask_report, make_components, topic_questions  # noqa: E402
from eval.chatbot_runner import CallCap, ExtractiveFakeLLM, load_questions  # noqa: E402
from eval.config import JUDGE_CACHE_DIR, RESULTS_DIR  # noqa: E402
from eval.datasets import REPORTS_DIR, load_qa_set  # noqa: E402
from eval.judge import Judge, JudgeLimitReached  # noqa: E402
from eval.metrics.chatbot_metrics import chat_quality, references_from_qa, references_from_questions  # noqa: E402

REAL_REPORTS = ROOT / "eval" / "fixtures" / "real_reports"
FIXTURE_QUESTIONS = ROOT / "eval" / "fixtures" / "questions"


class FakeJudgeModel:
    """A fixed, valid chat-quality answer for every prompt: only proves that the pieces connect."""

    def invoke(self, messages, config=None, **kwargs):
        return AIMessage(content=json.dumps({
            "answer_statements": [{"statement": "stand-in", "supported": True}], "excerpt_relevant": [True],
            "reference_statements": [{"statement": "stand-in", "in_excerpts": True}], "relevancy": 4,
            "reason": "fake judge",
        }))  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--real-llm", action="store_true", help="real chat model and judge (needs keys in .env)")
    parser.add_argument("--max-calls", type=int, default=200, help="cap on chat-model calls and on judge calls")
    parser.add_argument("--rpm", type=float, default=10, help="chat-model calls per minute at most (0 = no pacing)")
    parser.add_argument("--backend", choices=("ragas", "judge"), default=None,
                        help="default: ragas with --real-llm, judge without")  # fmt: skip
    parser.add_argument("--topics", help="comma-separated topic ids (default: all frozen topics)")
    parser.add_argument("--no-real-reports", action="store_true", help="skip the 6 real reports")
    args = parser.parse_args(argv)
    backend = args.backend or ("ragas" if args.real_llm else "judge")

    if args.real_llm:
        from app.chatbot import deps

        inner = getattr(deps.shared_components().engine, "llm", None)
        if inner is None:
            print("No real chat model is configured (set the keys in .env).")
            return 1
        chat_llm = CallCap(inner=inner, limit=args.max_calls, min_interval=60 / args.rpm if args.rpm > 0 else 0.0)
        judge = Judge.from_provider(max_calls=args.max_calls)
    else:
        chat_llm = ExtractiveFakeLLM()
        judge = Judge(llm=FakeJudgeModel(), model_name="fake/judge", cache_dir=JUDGE_CACHE_DIR.parent / "judge-fake",
                      calls_per_minute=0)  # fmt: skip
    components = make_components(chat_llm)
    print(f"Chat model: {'real' if args.real_llm else 'stand-in'} | judge: {judge.model_name} | backend: {backend}\n")

    qa = load_qa_set()
    wanted = {t.strip() for t in (args.topics or "").split(",") if t.strip()}
    jobs: list[tuple[str, dict, list, dict]] = []
    for path in sorted(REPORTS_DIR.glob("t*.json")):
        if wanted and path.stem not in wanted:
            continue
        questions = topic_questions(qa, path.stem)
        jobs.append((path.stem, json.loads(path.read_text(encoding="utf-8")), questions, references_from_qa(
            q for q in qa if q.topic_id == path.stem)))
    if not args.no_real_reports:
        for path in sorted(REAL_REPORTS.glob("*.json")):
            report = json.loads(path.read_text(encoding="utf-8"))
            questions = load_questions(FIXTURE_QUESTIONS / f"{path.stem}.json", report)
            jobs.append((path.stem, report, questions, references_from_questions(questions)))

    results: dict[str, dict] = {}
    status = 0
    try:
        for name, report, questions, references in jobs:
            outcomes, summary = ask_report(report, questions, components)
            quality = chat_quality(outcomes, references, judge, embeddings=components.embedder, backend=backend)
            results[name] = {"summary": summary, "quality": quality.model_dump()}
            print(f"{name}: {quality.counts} {quality.averages}")
    except JudgeLimitReached as exc:
        print(f"\nStopped: {exc}. Run again later (cached answers cost nothing).")
        status = 2

    averages = {m: _mean([r["quality"]["averages"][m] for r in results.values()]) for m in
                ("faithfulness", "answer_relevancy", "context_precision", "context_recall")}  # fmt: skip
    out = RESULTS_DIR / f"chat_quality_{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "real_llm": args.real_llm, "backend": backend, "judge_model": judge.model_name,
        "judge_stats": judge.stats.as_dict(), "averages": averages, "reports": results,
        "created": datetime.now(UTC).isoformat(),
    }  # fmt: skip
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print("\nAVERAGES", averages, "| judge", judge.stats.as_dict())
    print("Results:", out)
    return status


def _mean(values: list[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return round(sum(present) / len(present), 4) if present else None


if __name__ == "__main__":
    raise SystemExit(main())
