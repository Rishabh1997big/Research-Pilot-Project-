"""E2 (B1): make the frozen topic reports the chatbot questions are answered from (needs keys in .env; costs AI calls).

    uv run python scripts/freeze_topic_reports.py                          # every topic in eval/topics.json
    uv run python scripts/freeze_topic_reports.py --topics t01,t02 --max-calls 300 --rpm 20

For each topic: runs the research agent once with the version 2 settings (verifier on) and saves the report JSON to
eval/fixtures/topic_reports/<topic_id>.json. The searches and pages it read go into the evaluation's own cache
(eval/cache/research/), so E7 can rerun the same topics on the same pages (cache_mode=readonly).

- Resumable: topics already saved are skipped; a stop (call cap, free limit) loses nothing.
- Limits: --max-calls caps the AI calls of the whole script; --rpm paces them (the app uses the same keys).
- Failures are listed, never hidden: every attempt is recorded in _manifest.json (status, reason, metrics); a failed
  topic has no report file, so the next run tries it again. Two failures in a row stop the run (likely a limit).
- Nothing goes to the chatbot's knowledge base (kb_mode off) and nothing is written into data/.
- Saved reports never change: delete a file only to freeze that topic again on purpose (and say so in the README).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.agents.research.config import ResearchConfig  # noqa: E402
from app.agents.research.evaluate import run_research_sync  # noqa: E402
from eval.datasets import load_topics  # noqa: E402

OUT_DIR = ROOT / "eval" / "fixtures" / "topic_reports"
CACHE_DIR = ROOT / "eval" / "cache" / "research"
RUN_FILES_DIR = ROOT / "eval" / "cache" / "freeze_runs"
MANIFEST = "_manifest.json"
V2 = {"verify_enabled": True, "version_tag": "v2"}  # the version 2 settings (eval/config.py VERSIONS["v2"] in E1)
PER_TOPIC_MAX_CALLS = 150  # the research agent's own default
OK_STATUSES = {"completed", "completed_with_warnings"}
MAX_FAILURES_IN_A_ROW = 2


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def write_json(path: Path, value: Any) -> None:
    """Atomic: a temporary file next to it, then os.replace (a crash never leaves half a report)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def load_manifest(out_dir: Path) -> dict[str, Any]:
    path = out_dir / MANIFEST
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"created_at": now_iso(), "settings": V2, "topics": {}}


def model_names(config: ResearchConfig) -> dict[str, str]:
    """The model per research role ("provider/model"); roles left empty use app.llm's default model, which falls back
    to the other provider's model when that one is configured (recorded as "fallback")."""
    from app.config import settings
    from app.llm import provider

    primary = provider.active_provider(settings)
    default = provider.model_key_for(primary, settings)  # model_key(get_llm()) names the fallback wrapper class
    names = {"app_default": default}
    other = next(p for p in provider.PROVIDERS if p != primary)
    if provider.is_configured(other, settings):
        names["fallback"] = provider.model_key_for(other, settings)
    for role in ("default", "planner", "writer", "verifier", "cheap"):
        names[role] = getattr(config, f"llm_{role}").strip() or config.llm_default.strip() or default
    return names


def overrides(max_calls: int, rpm: int, cache_dir: Path) -> dict[str, Any]:
    return {
        **V2,
        "cache_mode": "readwrite",
        "cache_dir": cache_dir,
        "kb_mode": "off",  # evaluation never feeds the chatbot's knowledge base
        "checkpoint_db": RUN_FILES_DIR / "checkpoints.sqlite",  # unused by run_research_sync; kept out of data/
        "runs_db": RUN_FILES_DIR / "runs.sqlite",
        "max_llm_calls": max_calls,
        "llm_rpm": rpm,
    }


def freeze(topic_ids: list[str] | None, max_calls: int, rpm: int, out_dir: Path, cache_dir: Path) -> int:
    topics = load_topics()
    if topic_ids:
        unknown = sorted(set(topic_ids) - {t.id for t in topics})
        if unknown:
            raise SystemExit(f"Unknown topic ids: {', '.join(unknown)}")
        topics = [t for t in topics if t.id in topic_ids]

    manifest = load_manifest(out_dir)
    base = ResearchConfig.from_env()
    manifest["models"] = model_names(base)
    used = 0
    failures_in_a_row = 0
    for topic in topics:
        if (out_dir / f"{topic.id}.json").exists():
            print(f"{topic.id}: already frozen, skipped")
            continue
        remaining = max_calls - used
        if remaining <= 0:
            print(f"Stopped: the cap of {max_calls} AI calls is reached. Run again later to continue.")
            break
        print(f"{topic.id}: {topic.topic} ...", flush=True)
        started = time.perf_counter()
        entry: dict[str, Any] = {"topic": topic.topic, "attempted_at": now_iso()}
        try:
            result = run_research_sync(
                topic.topic, overrides(min(PER_TOPIC_MAX_CALLS, remaining), rpm, cache_dir), config=base
            )
        except Exception as exc:  # fail soft: list it and go on
            entry.update(status="error", reason=f"{type(exc).__name__}: {str(exc)[:200]}")
        else:
            used += int(result.state_metrics.get("llm_calls", 0))
            entry.update(
                status=result.status,
                run_id=result.run_id,
                metrics=result.state_metrics,
                warnings=result.warnings[:20],
            )
            report = result.report_json
            if result.status in OK_STATUSES and report and report.get("sections"):
                write_json(out_dir / f"{topic.id}.json", report)
                entry["report_id"] = report.get("report_id")
                entry["saved"] = True
            else:
                entry["reason"] = f"no usable report (status {result.status})"
        entry["seconds"] = round(time.perf_counter() - started, 1)
        manifest["topics"][topic.id] = entry
        manifest["updated_at"] = now_iso()
        write_json(out_dir / MANIFEST, manifest)
        print(f"{topic.id}: {entry['status']}{' (saved)' if entry.get('saved') else ' - ' + entry.get('reason', '')}"
              f" in {entry['seconds']} s; AI calls so far {used}", flush=True)  # fmt: skip

        failures_in_a_row = 0 if entry.get("saved") else failures_in_a_row + 1
        if failures_in_a_row >= MAX_FAILURES_IN_A_ROW:
            print(f"Stopped: {failures_in_a_row} topics failed in a row (likely a free limit). Run again later.")
            break

    write_json(out_dir / MANIFEST, manifest)  # also when nothing ran: keeps the model names current
    all_ids = [t.id for t in load_topics()]
    missing = [i for i in all_ids if not (out_dir / f"{i}.json").exists()]
    print(f"Frozen: {len(all_ids) - len(missing)} of {len(all_ids)}; missing: {', '.join(missing) or 'none'}")
    return 0 if not missing else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--topics", help="comma-separated topic ids (default: all)")
    parser.add_argument("--max-calls", type=int, default=1500, help="cap on AI calls for this whole run")
    parser.add_argument("--rpm", type=int, default=20, help="AI calls per minute (0 = no pacing)")
    parser.add_argument("--out-dir", type=Path, default=OUT_DIR)
    parser.add_argument("--cache-dir", type=Path, default=CACHE_DIR)
    args = parser.parse_args(argv)
    if args.max_calls <= 0:
        parser.error("--max-calls must be positive")
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    topic_ids = [t.strip() for t in args.topics.split(",") if t.strip()] if args.topics else None
    return freeze(topic_ids, args.max_calls, args.rpm, args.out_dir, args.cache_dir)


if __name__ == "__main__":
    raise SystemExit(main())
