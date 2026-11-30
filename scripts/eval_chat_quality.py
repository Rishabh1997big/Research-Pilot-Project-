"""E6: chat quality (faithfulness, answer relevancy, context precision and recall) on the frozen reports.

    uv run python scripts/eval_chat_quality.py                                  # stand-ins: checks the plumbing only
    uv run python scripts/eval_chat_quality.py --real-llm --max-calls 120       # the real chat model and judge
    uv run python scripts/eval_chat_quality.py --real-llm --topics t01,t07 --backend ragas   # needs --extra eval

Questions: the answerable questions of eval/qa_set.json on their topic's frozen report (eval/fixtures/topic_reports),
and, with --fixtures, the answerable and follow-up questions of the 6 frozen real reports (eval/fixtures/questions).
Everything runs in a temporary chat data folder (never data/chatbot). Without --real-llm, the chat model is the free
extractive stand-in and the judge a stand-in too: the numbers then mean nothing; it only proves the run works.
--max-calls caps the judge's AI calls, --max-chat-calls the chat model's. Results go to
eval/results/chat_quality_<time>.json and a table is printed. Never prints keys.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["CHATBOT_DATA_DIR"] = tempfile.mkdtemp(prefix="researchpilot-chatquality-")
os.environ["LANGSMITH_TRACING"] = "false"
os.environ.setdefault("GRAPH_ROUTER", "true")
os.environ.setdefault("GUARDRAIL", "warn")

from eval.chat_eval import ask_report, chat_components, fixture_references, topic_questions  # noqa: E402
from eval.chatbot_runner import CallCap, ExtractiveFakeLLM, load_questions  # noqa: E402
from eval.datasets import frozen_report, load_topics  # noqa: E402
from eval.judge import Judge, JudgeStop  # noqa: E402
from eval.metrics.chatbot_metrics import METRICS, chat_quality, samples_from  # noqa: E402

FIXTURE_TYPES = {"answerable", "followup"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--real-llm", action="store_true", help="the real chat model and judge (keys in .env)")
    parser.add_argument("--backend", choices=("judge", "ragas"), default="judge")
    parser.add_argument("--topics", help="comma-separated topic ids (default: every frozen topic)")
    parser.add_argument("--fixtures", action="store_true", help="also the 6 frozen real reports' questions")
    parser.add_argument("--max-calls", type=int, default=120, help="cap on the judge's AI calls")
    parser.add_argument("--max-chat-calls", type=int, default=150, help="cap on the chat model's AI calls")
    args = parser.parse_args()

    from app.llm import provider
    from eval.fake_models import PlumbingJudge

    chat_llm = (
        CallCap(inner=provider.get_llm(temperature=0.0), limit=args.max_chat_calls, min_interval=3.0)
        if args.real_llm
        else ExtractiveFakeLLM()
    )
    components = chat_components(chat_llm)
    judge = Judge(max_calls=args.max_calls) if args.real_llm else Judge(llm=PlumbingJudge(), model_name="stand-in")
    wanted = set(args.topics.split(",")) if args.topics else None
    outcomes, references = [], {}
    for topic in load_topics():
        report = frozen_report(topic.id)
        if report is None or (wanted and topic.id not in wanted):
            continue
        questions, refs = topic_questions(topic.id)
        asked = [q for q in questions if not q.must_refuse]
        outcomes += ask_report(report, asked, components)
        references.update(refs)
    if args.fixtures:
        for path in sorted((ROOT / "eval" / "fixtures" / "questions").glob("*.json")):
            report_path = ROOT / "eval" / "fixtures" / "real_reports" / path.name
            if not report_path.exists():
                continue
            report = json.loads(report_path.read_text(encoding="utf-8"))
            questions = [q for q in load_questions(path, report) if q.type in FIXTURE_TYPES]
            outcomes += ask_report(report, questions, components)
            references.update(fixture_references(questions))

    samples = samples_from(outcomes, references)
    try:
        if args.backend == "ragas":
            result = chat_quality(samples, backend="ragas", llm=provider.get_llm(temperature=0.0),
                                  embeddings=components.embedder)  # fmt: skip
        else:
            result = chat_quality(samples, judge=judge)
    except JudgeStop as stop:
        print(f"Stopped: {stop}")
        return 1
    print(f"Backend: {args.backend} | model: {'real' if args.real_llm else 'stand-ins (plumbing only)'} | "
          f"questions scored: {len(samples)} of {len(outcomes)} asked | judge calls {judge.stats.calls}, "
          f"cache hits {judge.stats.cache_hits}")  # fmt: skip
    print(f"  {'type':12} {'n':>3}  " + "  ".join(f"{m[:18]:>18}" for m in METRICS))
    for kind, means in [("OVERALL", result["overall"]), *result["by_type"].items()]:
        cells = "  ".join(f"{'-' if means[m] is None else f'{means[m]:.3f}':>18}" for m in METRICS)
        print(f"  {kind:12} {means['questions']:>3}  {cells}")
    out = ROOT / "eval" / "results" / f"chat_quality_{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"real_llm": args.real_llm, **result}, indent=2), encoding="utf-8")
    print("Results:", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
