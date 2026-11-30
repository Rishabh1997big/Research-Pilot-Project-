"""E1 (B0): the evaluation results format (task file section 2.3), one JSON file per run in eval/results/.

    run = load_or_new("v1-2026-12-01", version_tag="v1", config=version_config("v1"), models={"judge": name})
    for topic in topics:
        if topic.id in done_topics(run):
            continue                                   # resume: done topics are skipped, errors are tried again
        result = TopicResult(topic_id=topic.id, topic=topic.topic, status="done")
        result.set_metric("report_metrics", "sources", 12)
        result.fail_metric("report_metrics", "coverage", "judge reply invalid twice")
        upsert_topic(run, result)
        save_run(run)                                  # after EVERY topic; atomic

Rules checked on every save and load:
- every metric value is a number or null (no text, no true/false);
- every null metric has an error naming it ("report_metrics.coverage"), so a missing number always says why;
- a topic with status "error" or "skipped" has at least one error;
- topic ids are unique within a run.
"""

from __future__ import annotations

import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, StrictFloat, StrictInt, field_validator, model_validator

from eval.config import RESULTS_DIR

MetricValue = StrictInt | StrictFloat | None
Metrics = dict[str, MetricValue]
METRIC_GROUPS = ("report_metrics", "chatbot_metrics", "system_metrics")
RUN_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class MetricError(BaseModel):
    """Why a metric (or a whole topic, when `metric` is None) has no value."""

    metric: str | None = None  # "<group>.<name>", e.g. "report_metrics.coverage"; None = the topic as a whole
    reason: str = Field(min_length=1)


class TopicResult(BaseModel):
    topic_id: str = Field(min_length=1)
    topic: str
    status: Literal["done", "error", "skipped"]
    report_id: str | None = None
    report_metrics: Metrics = Field(default_factory=dict)
    chatbot_metrics: Metrics = Field(default_factory=dict)
    system_metrics: Metrics = Field(default_factory=dict)
    errors: list[MetricError] = Field(default_factory=list)

    @model_validator(mode="after")
    def _nulls_have_reasons(self) -> TopicResult:
        explained = {e.metric for e in self.errors}
        missing = [
            f"{group}.{name}"
            for group in METRIC_GROUPS
            for name, value in getattr(self, group).items()
            if value is None and f"{group}.{name}" not in explained
        ]
        if missing:
            raise ValueError(f"Topic {self.topic_id}: null metrics without a reason in errors: {', '.join(missing)}")
        if self.status != "done" and not self.errors:
            raise ValueError(f"Topic {self.topic_id}: status {self.status!r} needs a reason in errors")
        return self

    def set_metric(self, group: str, name: str, value: int | float) -> None:
        _check_group(group)
        getattr(self, group)[name] = value

    def fail_metric(self, group: str, name: str, reason: str) -> None:
        """Record a metric as null with the reason (fail soft: the other metrics go on)."""
        _check_group(group)
        getattr(self, group)[name] = None
        self.errors.append(MetricError(metric=f"{group}.{name}", reason=reason))


class RunResult(BaseModel):
    run_name: str
    version_tag: str
    config: dict[str, Any] = Field(default_factory=dict)
    models: dict[str, str] = Field(default_factory=dict)  # role -> model name, e.g. {"judge": "groq/openai/..."}
    prompt_versions: dict[str, str] = Field(default_factory=dict)  # judge prompt kind -> version used in this run
    started_at: str = Field(default_factory=now_iso)
    finished_at: str | None = None
    topics: list[TopicResult] = Field(default_factory=list)
    summary: Metrics = Field(default_factory=dict)

    @field_validator("run_name")
    @classmethod
    def _safe_name(cls, value: str) -> str:
        if not RUN_NAME.match(value):
            raise ValueError("run_name may use letters, digits, '.', '_' and '-' only (it is the file name)")
        return value

    @model_validator(mode="after")
    def _unique_topics(self) -> RunResult:
        ids = [t.topic_id for t in self.topics]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"Duplicate topic ids in run {self.run_name}: {', '.join(duplicates)}")
        return self


def _check_group(group: str) -> None:
    if group not in METRIC_GROUPS:
        raise ValueError(f"Unknown metric group {group!r}; groups are {', '.join(METRIC_GROUPS)}")


def run_path(run_name: str, results_dir: Path | str = RESULTS_DIR) -> Path:
    if not RUN_NAME.match(run_name):
        raise ValueError(f"Invalid run name {run_name!r}")
    return Path(results_dir) / f"{run_name}.json"


def save_run(run: RunResult, results_dir: Path | str = RESULTS_DIR) -> Path:
    """Validate and write the run atomically: a temporary file in the same folder, then os.replace, so a crash or a
    full disk never leaves a half-written results file (the old one stays as it was)."""
    checked = RunResult.model_validate(run.model_dump())  # in-place changes (set_metric, appends) are checked here
    path = run_path(checked.run_name, results_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, checked.model_dump_json(indent=2))
    return path


def write_atomic(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def load_run(run_name: str, results_dir: Path | str = RESULTS_DIR) -> RunResult:
    return RunResult.model_validate_json(run_path(run_name, results_dir).read_text(encoding="utf-8"))


def load_or_new(
    run_name: str,
    *,
    version_tag: str,
    config: dict[str, Any] | None = None,
    models: dict[str, str] | None = None,
    prompt_versions: dict[str, str] | None = None,
    results_dir: Path | str = RESULTS_DIR,
) -> RunResult:
    """The saved run to resume, or a new one. Resuming a run under another version tag is refused, so v1 and v2
    results never mix in one file."""
    path = run_path(run_name, results_dir)
    if path.exists():
        run = load_run(run_name, results_dir)
        if run.version_tag != version_tag:
            raise ValueError(f"Run {run_name} was saved as {run.version_tag}, not {version_tag}; use another name")
        return run
    return RunResult(
        run_name=run_name,
        version_tag=version_tag,
        config=config or {},
        models=models or {},
        prompt_versions=prompt_versions or {},
    )


def done_topics(run: RunResult) -> set[str]:
    """Topic ids already finished; topics with status "error" or "skipped" are tried again on resume."""
    return {t.topic_id for t in run.topics if t.status == "done"}


def upsert_topic(run: RunResult, result: TopicResult) -> None:
    """Add a topic result, replacing an earlier one for the same topic (a retried error)."""
    run.topics = [t for t in run.topics if t.topic_id != result.topic_id] + [result]
