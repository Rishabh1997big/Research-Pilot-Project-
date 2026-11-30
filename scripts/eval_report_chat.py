"""Evaluate the report chatbot on the question fixtures (RAGBOT_TASKS.md T15).

    uv run python scripts/eval_report_chat.py                      # stand-in AI model: free, deterministic
    uv run python scripts/eval_report_chat.py --real-llm --max-calls 60   # the real model, with a hard cap on calls
    uv run python scripts/eval_report_chat.py --only 8de61c69e6e6  # one report

Reports come from eval/fixtures/reports/ (synthetic), eval/fixtures/real_reports/ and contracts/samples/; each needs
a question file in eval/fixtures/questions/<report_id>.json. Everything runs in a temporary data folder (never
data/chatbot) with the real embedding model, hybrid search and reranker. Results go to
eval/results/chatbot_<time>.json; a table is printed.
Exit code 1 if any question errored.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["CHATBOT_DATA_DIR"] = tempfile.mkdtemp(prefix="researchpilot-eval-")
os.environ["LANGSMITH_TRACING"] = "false"
os.environ.setdefault("GRAPH_ROUTER", "true")  # the fixed "not in the report" reply needs the router
os.environ.setdefault("GUARDRAIL", "warn")

from app.chatbot import deps  # noqa: E402
from app.chatbot.chat.engine import LangGraphEngine  # noqa: E402
from app.chatbot.config import get_settings  # noqa: E402
from app.chatbot.kb.ingest import ingest_report  # noqa: E402
from app.chatbot.kb.schema import parse_report  # noqa: E402
from eval.chatbot_runner import (  # noqa: E402
    CallCap,
    ExtractiveFakeLLM,
    Outcome,
    load_questions,
    run_report,
    summarize,
)

REPORT_DIRS = (
    ROOT / "eval" / "fixtures" / "reports",  # synthetic test reports
    ROOT / "eval" / "fixtures" / "real_reports",  # real reports frozen for the Step 1 baseline
    ROOT / "contracts" / "samples",
)
QUESTIONS = ROOT / "eval" / "fixtures" / "questions"


def find_report(report_id: str) -> Path | None:
    for directory in REPORT_DIRS:
        for path in directory.glob("*.json"):
            try:
                if json.loads(path.read_text(encoding="utf-8")).get("report_id") == report_id:
                    return path
            except ValueError:
                continue
    return None


def fmt(value: float | None) -> str:
    return "-" if value is None else f"{value:.2f}"


def problem(outcome: dict, real_llm: bool) -> str | None:
    """Why a question went wrong (None when it went as expected)."""
    if outcome["error"]:
        return outcome["error"]
    if outcome["refused"] and not outcome["must_refuse"]:
        return "refused wrongly"
    if outcome["must_refuse"] and not outcome["refused"]:
        return (
            "answered instead of refusing" if real_llm else "answered (the stand-in cannot abstain; needs --real-llm)"
        )
    if outcome["hit"] is False:
        return "no excerpt from the expected section"
    if outcome["facts_in_context"] is False:
        return "facts missing from the excerpts"
    return None


def print_report(report_id: str, result: dict, seconds: float, real_llm: bool) -> None:
    print(f"{report_id}: {result['summary']['questions']} questions in {seconds:.1f}s")
    print("  type          n   refusal  wrong-ref  hit    facts(ctx)  facts(ans)")
    for kind, t in result["by_type"].items():
        print(
            f"  {kind:<12} {t['questions']:>2}   {fmt(t['refusal_recall']):>6}  {fmt(t['wrong_refusal_rate']):>8}  "
            f"{fmt(t['retrieval_hit_rate']):>4}  {fmt(t['fact_recall_context']):>9}  {fmt(t['fact_match_answer']):>9}"
        )
    for o in result["outcomes"]:
        if why := problem(o, real_llm):
            print(f"    ! {o['id']} [{o['type']}] {why}: {o['question'][:70]}")
    print()


def choose_llm(args: argparse.Namespace, components: deps.Components) -> object | None:
    if not args.real_llm:
        return ExtractiveFakeLLM()
    inner = getattr(components.engine, "llm", None)
    if inner is None:
        print("No real model is configured (set the keys in .env).", components.missing)
        return None
    return CallCap(inner=inner, limit=args.max_calls, min_interval=60 / args.rpm if args.rpm > 0 else 0.0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--real-llm", action="store_true", help="use the real model (needs keys in .env)")
    parser.add_argument("--max-calls", type=int, default=60, help="hard cap on real model calls (default 60)")
    parser.add_argument("--rpm", type=float, default=10, help="real model calls per minute at most (0 = no pacing)")
    parser.add_argument("--only", help="one report id")
    parser.add_argument("--reports", help="comma-separated report ids")
    parser.add_argument("--types", help="comma-separated question types to ask (default: all)")
    parser.add_argument("--out", type=Path, default=ROOT / "eval" / "results")
    parser.add_argument("--questions", type=Path, default=QUESTIONS,
                        help="folder of <report_id>.json question files (default: the 301-question set)")  # fmt: skip
    args = parser.parse_args(argv)

    wanted = {r.strip() for r in (args.reports or "").split(",") if r.strip()}
    types = {t.strip() for t in (args.types or "").split(",") if t.strip()}
    files = [
        f for f in sorted(args.questions.glob("*.json"))
        if (not args.only or f.stem == args.only) and (not wanted or f.stem in wanted)
    ]
    if not files:
        print("No question files found.")
        return 1
    components = deps.shared_components()
    if components.retriever is None or components.store is None or components.embedder is None:
        print("The search stack is not available:", components.missing)
        return 1
    llm = choose_llm(args, components)
    if llm is None:
        return 1
    settings = get_settings()
    claim_check = settings.report_claim_check if args.real_llm else "off"
    components.engine = LangGraphEngine(
        llm,
        components.retriever,
        [],
        router=settings.graph_router,
        guardrail=settings.guardrail,
        claim_check=claim_check,
    )
    model = f"real (cap {args.max_calls} calls)" if args.real_llm else "extractive stand-in"
    print(f"Model: {model} | router={settings.graph_router} guardrail={settings.guardrail} "
          f"rerank_min_score={settings.rerank_min_score}\n")  # fmt: skip

    results: dict[str, dict] = {}
    outcomes: list[Outcome] = []
    for file in files:
        path = find_report(file.stem)
        if path is None:
            print(f"SKIP {file.name}: no report with that id in {[d.name for d in REPORT_DIRS]}")
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        ingest_report(parse_report(data), embedder=components.embedder, store=components.store)
        chunks = {c.id: c.text for c in components.store.all_chunks({"report_id": file.stem})}
        started = time.time()
        questions = [q for q in load_questions(file, data) if not types or q.type in types]
        results[file.stem] = run_report(file.stem, questions, components, chunks)
        outcomes += [Outcome(**o) for o in results[file.stem]["outcomes"]]
        print_report(file.stem, results[file.stem], time.time() - started, args.real_llm)

    overall = summarize(outcomes)
    by_type = {t: summarize([o for o in outcomes if o.type == t]) for t in sorted({o.type for o in outcomes})}
    print("\nBY CATEGORY (all reports)")
    for kind, m in by_type.items():
        print(f"  {kind:13} n={m['questions']:3} refused-when-should={m['refusal_recall']} "
              f"wrongly-refused={m['wrong_refusal_rate']} section-found={m['retrieval_hit_rate']} "
              f"facts-reach-AI={m['fact_recall_context']} facts-in-answer={m['fact_match_answer']} "
              f"greeting-no-search={m['no_search_ok_rate']}")
    print("OVERALL", {k: v for k, v in overall.items() if k != "latency_ms"}, "| latency ms:", overall["latency_ms"])
    args.out.mkdir(parents=True, exist_ok=True)
    out = args.out / f"chatbot_{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.json"
    run = {
        "real_llm": args.real_llm, "router": settings.graph_router, "guardrail": settings.guardrail,
        "rerank_min_score": settings.rerank_min_score, "created": datetime.now(UTC).isoformat(),
    }  # fmt: skip
    payload = {"run": run, "overall": overall, "by_type": by_type, "reports": results}
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print("Results:", out)
    return 1 if overall["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
