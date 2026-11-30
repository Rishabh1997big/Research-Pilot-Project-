"""T05 (Aasritha): load and check the test topics and the chatbot Q&A set.

    from eval.datasets import load_topics, load_qa_set

    topics = load_topics()                          # 30 Topic objects
    qa = load_qa_set(require_answers=True)          # for evaluation runs: fails while expected answers are missing

Every load checks the files, so a typo in the JSON fails loudly instead of skewing the scores:
unique IDs and questions, every question points at an existing topic, every answerable question checks one of its
topic's expected aspects, every unanswerable question says why, and every topic has both kinds of question.

Expected answers for answerable questions are written from the frozen topic reports (eval/fixtures/topic_reports/,
see README.md), because the chatbot answers from the report. Each answer names the report sections it comes from
(expected_sections), and every such section must exist in its topic's frozen report. pending_answers() lists the
answerable questions still without an answer.
"""

import json
from collections import Counter
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

M = TypeVar("M", bound=BaseModel)

EVAL_DIR = Path(__file__).resolve().parent
TOPICS_FILE = EVAL_DIR / "topics.json"
QA_FILE = EVAL_DIR / "qa_set.json"
REPORTS_DIR = EVAL_DIR / "fixtures" / "topic_reports"  # the frozen topic reports, one <topic_id>.json each

MIN_TOPICS = 10  # the brief asks for 10 to 15 test topics
MIN_ASPECTS = 3


class DatasetError(ValueError):
    """The topics or Q&A file is invalid."""


class Topic(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^t\d{2,3}$")
    topic: str = Field(min_length=5)
    expected_aspects: list[str] = Field(min_length=MIN_ASPECTS)  # used by the coverage metric


class QAItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^q\d{2,3}$")
    topic_id: str
    question: str = Field(min_length=5)
    answerable: bool
    aspect: str | None = None  # answerable: the expected aspect of the topic this question checks
    expected_answer: str | None = None  # answerable: written from the frozen report
    expected_sections: list[str] = Field(default_factory=list)  # answerable: the report sections the answer is in
    reason: str | None = None  # unanswerable: why the report cannot contain the answer

    @model_validator(mode="after")
    def _fields_match_answerable(self) -> "QAItem":
        if self.answerable:
            if not self.aspect:
                raise ValueError("an answerable question needs the aspect it checks")
            if self.reason:
                raise ValueError("an answerable question has no reason; that field is for unanswerable ones")
            if (self.expected_answer or "").strip() and not self.expected_sections:
                raise ValueError("an expected answer needs at least one expected section")
        else:
            if not self.reason:
                raise ValueError("an unanswerable question needs a reason")
            if self.aspect or self.expected_answer or self.expected_sections:
                raise ValueError("an unanswerable question has no aspect, expected_answer or expected_sections")
        return self


def load_topics(path: Path = TOPICS_FILE) -> list[Topic]:
    topics = [_parse(Topic, row, path) for row in _read(path)]
    if len(topics) < MIN_TOPICS:
        raise DatasetError(f"{path.name}: {len(topics)} topics, the brief asks for at least {MIN_TOPICS}")
    _no_duplicates(path, "topic ID", [t.id for t in topics])
    _no_duplicates(path, "topic", [t.topic.lower() for t in topics])
    for topic in topics:
        _no_duplicates(path, f"aspect in {topic.id}", [a.lower() for a in topic.expected_aspects])
    return topics


def load_qa_set(
    path: Path = QA_FILE,
    topics: list[Topic] | None = None,
    require_answers: bool = False,
    reports_dir: Path | None = REPORTS_DIR,
) -> list[QAItem]:
    """The Q&A set, checked against the topics and (unless reports_dir is None) the frozen reports: every expected
    section must exist in its topic's report. require_answers=True for evaluation runs."""
    topics_by_id = {t.id: t for t in (topics if topics is not None else load_topics())}
    items = [_parse(QAItem, row, path) for row in _read(path)]
    _no_duplicates(path, "question ID", [q.id for q in items])
    _no_duplicates(path, "question", [q.question.lower() for q in items])

    for item in items:
        topic = topics_by_id.get(item.topic_id)
        if topic is None:
            raise DatasetError(f"{path.name}: {item.id} points at unknown topic {item.topic_id}")
        if item.answerable and item.aspect not in topic.expected_aspects:
            raise DatasetError(f"{path.name}: {item.id} checks {item.aspect!r}, which is not an aspect of {topic.id}")

    for topic_id in topics_by_id:
        kinds = {q.answerable for q in items if q.topic_id == topic_id}
        if kinds != {True, False}:
            raise DatasetError(f"{path.name}: {topic_id} needs both answerable and unanswerable questions")

    if require_answers and (pending := pending_answers(items)):
        raise DatasetError(f"{path.name}: expected_answer still missing for {', '.join(pending)}")
    if reports_dir is not None:
        _check_expected_sections(path, items, reports_dir)
    return items


def frozen_report_sections(topic_id: str, reports_dir: Path = REPORTS_DIR) -> set[str] | None:
    """The section ids of a topic's frozen report, or None when the topic has no frozen report."""
    report_path = reports_dir / f"{topic_id}.json"
    if not report_path.exists():
        return None
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
        return {s["section_id"] for s in report["sections"]}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise DatasetError(f"cannot read frozen report {report_path.name}: {exc}") from exc


def _check_expected_sections(path: Path, items: list[QAItem], reports_dir: Path) -> None:
    sections_by_topic: dict[str, set[str] | None] = {}
    for item in items:
        if not item.expected_sections:
            continue
        if item.topic_id not in sections_by_topic:
            sections_by_topic[item.topic_id] = frozen_report_sections(item.topic_id, reports_dir)
        known = sections_by_topic[item.topic_id]
        if known is None:
            raise DatasetError(f"{path.name}: {item.id} names sections, but {item.topic_id} has no frozen report")
        if unknown := sorted(set(item.expected_sections) - known):
            raise DatasetError(
                f"{path.name}: {item.id} names sections not in {item.topic_id}'s frozen report: {', '.join(unknown)}"
            )


def pending_answers(items: list[QAItem]) -> list[str]:
    """IDs of answerable questions that do not have an expected answer yet."""
    return [q.id for q in items if q.answerable and not (q.expected_answer or "").strip()]


def _read(path: Path) -> list[dict]:
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DatasetError(f"cannot read {path.name}: {exc}") from exc
    if not isinstance(rows, list):
        raise DatasetError(f"{path.name} must contain a JSON list")
    return rows


def _parse(model: type[M], row: object, path: Path) -> M:
    try:
        return model.model_validate(row)
    except ValidationError as exc:
        row_id = row.get("id", "?") if isinstance(row, dict) else "?"
        raise DatasetError(f"{path.name}: {row_id}: {exc.errors()[0]['msg']}") from exc


def _no_duplicates(path: Path, what: str, values: list[str]) -> None:
    if repeated := sorted(v for v, n in Counter(values).items() if n > 1):
        raise DatasetError(f"{path.name}: duplicate {what}: {', '.join(repeated)}")
