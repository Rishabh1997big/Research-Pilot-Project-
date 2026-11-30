"""Soak test for the report chatbot (RAGBOT_TASKS.md T18): every question fixture, several times, from several threads.

    uv run python scripts/soak_report_chat.py                 # stand-in model: free (3 rounds, 4 threads)
    uv run python scripts/soak_report_chat.py --rounds 10 --threads 8
    uv run python scripts/soak_report_chat.py --real-llm --max-calls 150

Uses the real search stack (embeddings, hybrid search, reranker) in a temporary data folder. While the questions run, a
background thread re-saves one report again and again, as a report that is being updated would. Exit code 0 only if:
no question raised an error, no answer contains a traceback, every source belongs to the report that was asked about,
and the same question gave the same refusal decision every round (with the stand-in model).
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import eval_report_chat as setup  # noqa: E402,I001  (sets the temporary data folder before the app is imported)

from app.chatbot import deps  # noqa: E402
from app.chatbot.chat.engine import LangGraphEngine  # noqa: E402
from app.chatbot.config import get_settings  # noqa: E402
from app.chatbot.kb.ingest import ingest_report  # noqa: E402
from app.chatbot.kb.schema import parse_report  # noqa: E402
from eval.chatbot_runner import Outcome, load_questions, run_question, summarize  # noqa: E402

ROOT = setup.ROOT


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--real-llm", action="store_true")
    parser.add_argument("--max-calls", type=int, default=150)
    args = parser.parse_args(argv)

    components = deps.shared_components()
    if components.retriever is None or components.store is None or components.embedder is None:
        print("The search stack is not available:", components.missing)
        return 1
    llm = setup.choose_llm(args, components)
    if llm is None:
        return 1
    settings = get_settings()
    components.engine = LangGraphEngine(
        llm,
        components.retriever,
        [],
        router=settings.graph_router,
        guardrail=settings.guardrail,
        claim_check=settings.report_claim_check if args.real_llm else "off",
    )
    jobs: list[tuple[str, object, dict[str, str]]] = []
    reports: dict[str, dict] = {}
    for file in sorted(setup.QUESTIONS.glob("*.json")):
        path = setup.find_report(file.stem)
        if path is None:
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        ingest_report(parse_report(data), embedder=components.embedder, store=components.store)
        reports[file.stem] = data
        chunks = {c.id: c.text for c in components.store.all_chunks({"report_id": file.stem})}
        jobs += [(file.stem, q, chunks) for q in load_questions(file, data)]
    total = len(jobs) * args.rounds
    print(f"Soak: {len(jobs)} questions x {args.rounds} rounds = {total} asks, {args.threads} threads")

    stop = threading.Event()
    resaves = {"n": 0, "errors": 0}
    victim = next(iter(reports))

    def resave() -> None:
        while not stop.is_set():
            try:
                ingest_report(parse_report(reports[victim]), embedder=components.embedder, store=components.store)
                resaves["n"] += 1
            except Exception:  # noqa: BLE001
                resaves["errors"] += 1
            time.sleep(0.05)

    writer = threading.Thread(target=resave, daemon=True)
    writer.start()
    started = time.time()
    with ThreadPoolExecutor(max_workers=args.threads) as pool:
        futures = [
            pool.submit(run_question, q, report_id, components, chunks)  # type: ignore[arg-type]
            for _ in range(args.rounds)
            for report_id, q, chunks in jobs
        ]
        outcomes: list[Outcome] = [f.result() for f in futures]
    stop.set()
    writer.join(timeout=30)

    problems: list[str] = []
    labels = [(report_id, q.id) for _ in range(args.rounds) for report_id, q, _chunks in jobs]
    decisions: dict[tuple[str, str], set[bool]] = {}
    for (report_id, qid), o in zip(labels, outcomes, strict=True):
        decisions.setdefault((report_id, qid), set()).add(o.refused)
        if o.error:
            problems.append(f"{report_id}/{qid}: error {o.error}")
        if "Traceback" in o.answer or "sk-" in o.answer:
            problems.append(f"{report_id}/{qid}: raw error or key-like text in the answer")
        if any(not s["chunk_id"].startswith(f"{report_id}:") for s in o.sources):
            problems.append(f"{report_id}/{qid}: a source came from another report")
    if not args.real_llm:
        problems += [
            f"{r}/{q}: refusal decision changed between rounds" for (r, q), d in decisions.items() if len(d) > 1
        ]
    if resaves["errors"]:
        problems.append(f"{resaves['errors']} background re-saves failed")

    summary = summarize(outcomes)
    print(f"Done in {time.time() - started:.1f}s; background re-saves: {resaves['n']}")
    print({k: v for k, v in summary.items() if k != "latency_ms"}, "| latency ms:", summary["latency_ms"])
    if problems:
        print(f"FAILED: {len(problems)} problem(s)")
        for line in problems[:20]:
            print("  -", line)
        return 1
    print("PASSED: no errors, no leaks between reports, stable decisions.")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    raise SystemExit(main())
