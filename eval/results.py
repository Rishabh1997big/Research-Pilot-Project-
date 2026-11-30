"""E1 (B0): one saved results file per evaluation run (task file section 2.3), saved after every topic.

    run = load_or_new("v2-2026-11-30", version_tag="v2", config={...}, models={...})
    if topic_id not in done_topics(run):
        run.upsert(TopicResult(topic_id=..., topic=..., status="done", report_metrics={...}, ...))
        save_run(run)                       # atomic: a temporary file, then os.replace
    run.summary                             # recomputed on every save: the mean of every metric over finished topics

Every metric is a number or null, and a null always has its reason in `errors` as "<family>.<metric>: <reason>"
(families: report_metrics, chatbot_metrics, system_metrics). Longer per-item results (each citation's verdict, each
question's scores) go in `details`, which is not averaged.
"""

from __future__ import annotations

import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from eval.config import RUNS_DIR

FAMILIES = ("report_metrics", "chatbot_metrics", "system_metrics")
Number = float | int | None

__all__ = ["RunResult", "TopicResult", "done_topics", "load_or_new", "load_run", "run_path", "save_run"]


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class TopicResult(BaseModel):
    topic_id: str
    topic: str
    status: Literal["done", "error", "skipped"]
    report_id: str | None = None
    report_metrics: dict[str, Number] = Field(default_factory=dict)
    chatbot_metrics: dict[str, Number] = Field(default_factory=dict)
    system_metrics: dict[str, Number] = Field(default_factory=dict)
    errors: list[str] = Field(default_factory=list)
    details: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _every_null_has_a_reason(self) -> TopicResult:
        explained = {e.split(":", 1)[0].strip() for e in self.errors}
        missing = [
            f"{family}.{name}"
            for family in FAMILIES
            for name, value in getattr(self, family).items()
            if value is None and f"{family}.{name}" not in explained
        ]
        if missing:
            raise ValueError(f"metrics without a value need a reason in errors: {', '.join(missing)}")
        if self.status != "done" and not self.errors:
            raise ValueError(f"a topic with status {self.status!r} needs a reason in errors")
        return self


class RunResult(BaseModel):
    run_name: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,80}$")
    version_tag: str
    config: dict[str, Any] = Field(default_factory=dict)
    models: dict[str, str] = Field(default_factory=dict)  # role -> "provider/model" (research, judge, chat)
    started_at: str = Field(default_factory=now)
    finished_at: str | None = None
    topics: list[TopicResult] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)

    def upsert(self, result: TopicResult) -> None:
        """Add a topic's result, replacing an earlier one for the same topic (a retried error)."""
        self.topics = [t for t in self.topics if t.topic_id != result.topic_id] + [result]

    def summarize(self) -> dict[str, Any]:
        done = [t for t in self.topics if t.status == "done"]
        summary: dict[str, Any] = {
            "topics": len(self.topics),
            "done": len(done),
            "errors": sum(1 for t in self.topics if t.status == "error"),
            "skipped": sum(1 for t in self.topics if t.status == "skipped"),
        }
        for family in FAMILIES:
            names = sorted({name for t in done for name in getattr(t, family)})
            means = {}
            for name in names:
                values = [v for t in done if (v := getattr(t, family).get(name)) is not None]
                means[name] = round(sum(values) / len(values), 4) if values else None
            summary[family] = means
        return summary


def run_path(run_name: str, directory: Path = RUNS_DIR) -> Path:
    RunResult.model_fields["run_name"]  # the pattern is checked when a RunResult is built
    if not run_name or "/" in run_name or "\\" in run_name or run_name.startswith("."):
        raise ValueError("not a valid run name")
    return directory / f"{run_name}.json"


def save_run(run: RunResult, directory: Path = RUNS_DIR) -> Path:
    run.summary = run.summarize()
    path = run_path(run.run_name, directory)
    directory.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=".run-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(run.model_dump_json(indent=2))
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return path


def load_run(run_name: str, directory: Path = RUNS_DIR) -> RunResult:
    return RunResult.model_validate_json(run_path(run_name, directory).read_text(encoding="utf-8"))


def load_or_new(
    run_name: str,
    *,
    version_tag: str,
    config: dict[str, Any] | None = None,
    models: dict[str, str] | None = None,
    directory: Path = RUNS_DIR,
) -> RunResult:
    """The saved run to resume, or a new one. Resuming with another version or config is refused: mixing two set-ups
    in one run would make its numbers meaningless."""
    path = run_path(run_name, directory)
    if not path.exists():
        return RunResult(run_name=run_name, version_tag=version_tag, config=config or {}, models=models or {})
    run = load_run(run_name, directory)
    if run.version_tag != version_tag or (config is not None and run.config != config):
        raise ValueError(f"run {run_name!r} was started with other settings; use a new run name")
    return run


def done_topics(run: RunResult) -> set[str]:
    """Topics a resumed run skips: finished ones. Errors are tried again."""
    return {t.topic_id for t in run.topics if t.status in ("done", "skipped")}
