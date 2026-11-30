import json

import pytest

from eval.datasets import (
    EVAL_DIR,
    DatasetError,
    frozen_report_sections,
    load_qa_set,
    load_topics,
    pending_answers,
)

# ---- the real files ----


def test_real_topics_are_valid():
    topics = load_topics()

    assert len(topics) == 30  # 15 original + 15 of other kinds (policy, science, comparison, history, news, ...)
    assert all(len(t.expected_aspects) >= 5 for t in topics)


def test_every_topic_has_a_kind_and_the_kinds_are_varied():
    kinds = json.loads((EVAL_DIR / "topic_kinds.json").read_text(encoding="utf-8"))
    assert set(kinds) == {t.id for t in load_topics()}
    assert len(set(kinds.values())) >= 15  # not just market-size topics


def test_bad_topics_say_what_the_topic_check_should_do():
    # utf-8 explicitly: the file has a non-English topic, and Windows reads files as cp1252 by default
    bad = json.loads((EVAL_DIR / "bad_topics.json").read_text(encoding="utf-8"))
    assert len(bad) >= 5
    assert all(b["expected"] in {"needs_clarification", "refused"} and b["topic"] and b["why"] for b in bad)


def test_real_qa_set_is_valid_and_balanced():
    qa = load_qa_set()

    assert len(qa) == 90
    assert sum(q.answerable for q in qa) == 60
    assert sum(not q.answerable for q in qa) == 30


def test_every_answerable_question_has_an_answer_from_the_frozen_reports():
    qa = load_qa_set(require_answers=True)  # also checks every expected section against its frozen report

    assert pending_answers(qa) == []
    answerable = [q for q in qa if q.answerable]
    assert all(q.expected_answer and q.expected_sections for q in answerable)
    assert all(not q.expected_sections for q in qa if not q.answerable)


def test_every_topic_has_a_frozen_report():
    for topic in load_topics():
        sections = frozen_report_sections(topic.id)
        assert sections, f"{topic.id} has no frozen report"


# ---- the checks catch bad data ----

ASPECTS = ["market size", "key players", "government policy"]
TOPICS = [{"id": f"t{n:02d}", "topic": f"Topic number {n}", "expected_aspects": ASPECTS} for n in range(1, 11)]


def answerable(qid: str, topic_id: str = "t01", **extra) -> dict:
    return {
        "id": qid,
        "topic_id": topic_id,
        "question": f"Question {qid}?",
        "answerable": True,
        "aspect": ASPECTS[0],
    } | extra


def unanswerable(qid: str, topic_id: str = "t01", **extra) -> dict:
    return {
        "id": qid,
        "topic_id": topic_id,
        "question": f"Question {qid}?",
        "answerable": False,
        "reason": "Off topic",
    } | extra


def full_qa_set() -> list[dict]:
    """A valid Q&A set: one answerable and one unanswerable question per topic."""
    rows = []
    for topic in TOPICS:
        rows += [answerable(f"q{len(rows) + 1:02d}", topic["id"]), unanswerable(f"q{len(rows) + 2:02d}", topic["id"])]
    return rows


def write(tmp_path, name: str, rows) -> object:
    path = tmp_path / name
    path.write_text(json.dumps(rows), encoding="utf-8")
    return path


def load(tmp_path, qa_rows, topic_rows=TOPICS, **kwargs):
    topics = load_topics(write(tmp_path, "topics.json", topic_rows))
    return load_qa_set(write(tmp_path, "qa.json", qa_rows), topics=topics, **kwargs)


def test_a_valid_synthetic_set_loads(tmp_path):
    assert len(load(tmp_path, full_qa_set())) == 20


@pytest.mark.parametrize(
    ("topic_rows", "message"),
    [
        (TOPICS[:9], "at least 10"),
        (TOPICS + [TOPICS[0]], "duplicate topic ID"),
        ([{**TOPICS[0], "expected_aspects": ["one", "two"]}, *TOPICS[1:]], "t01"),
        ([{**TOPICS[0], "expected_aspects": ["a", "b", "A"]}, *TOPICS[1:]], "duplicate aspect"),
        ([{**TOPICS[0], "extra": 1}, *TOPICS[1:]], "t01"),
    ],
)
def test_bad_topics_are_rejected(tmp_path, topic_rows, message):
    with pytest.raises(DatasetError, match=message):
        load_topics(write(tmp_path, "topics.json", topic_rows))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda rows: rows + [answerable("q01", "t02")], "duplicate question ID"),
        (lambda rows: rows + [answerable("q99", "t99")], "unknown topic t99"),
        (lambda rows: rows + [answerable("q99", aspect="not an aspect")], "not an aspect of t01"),
        (lambda rows: rows + [answerable("q99", aspect=None)], "needs the aspect"),
        (lambda rows: rows + [unanswerable("q99", reason=None)], "needs a reason"),
        (lambda rows: rows + [unanswerable("q99", expected_answer="Yes")], "no aspect, expected_answer"),
        (lambda rows: rows + [unanswerable("q99", expected_sections=["s1"])], "no aspect, expected_answer"),
        (lambda rows: rows + [answerable("q99", expected_answer="An answer")], "at least one expected section"),
        (lambda rows: [r for r in rows if not (r["topic_id"] == "t03" and not r["answerable"])], "t03 needs both"),
        (lambda rows: rows + [{**rows[0], "id": "q99"}], "duplicate question"),
    ],
)
def test_bad_questions_are_rejected(tmp_path, change, message):
    with pytest.raises(DatasetError, match=message):
        load(tmp_path, change(full_qa_set()))


def answered(rows: list[dict], sections: list[str] | None = None) -> list[dict]:
    extra = {"expected_answer": "An answer", "expected_sections": sections or ["s1"]}
    return [{**r, **extra} if r["answerable"] else r for r in rows]


def frozen_reports(tmp_path, section_ids=("s1", "s2")):
    reports = tmp_path / "reports"
    reports.mkdir()
    for topic in TOPICS:
        sections = [{"section_id": s, "title": s, "text": "x"} for s in section_ids]
        (reports / f"{topic['id']}.json").write_text(json.dumps({"sections": sections}), encoding="utf-8")
    return reports


def test_require_answers_passes_once_every_answer_is_written(tmp_path):
    assert len(load(tmp_path, answered(full_qa_set()), require_answers=True, reports_dir=None)) == 20


def test_require_answers_passes_when_every_section_is_in_the_frozen_report(tmp_path):
    reports = frozen_reports(tmp_path)

    assert len(load(tmp_path, answered(full_qa_set(), ["s1", "s2"]), require_answers=True, reports_dir=reports)) == 20


def test_a_section_missing_from_the_frozen_report_is_rejected(tmp_path):
    reports = frozen_reports(tmp_path)

    with pytest.raises(DatasetError, match="not in t01's frozen report: s9"):
        load(tmp_path, answered(full_qa_set(), ["s1", "s9"]), reports_dir=reports)


def test_sections_without_a_frozen_report_are_rejected(tmp_path):
    reports = frozen_reports(tmp_path)
    (reports / "t01.json").unlink()

    with pytest.raises(DatasetError, match="t01 has no frozen report"):
        load(tmp_path, answered(full_qa_set()), reports_dir=reports)


def test_a_broken_frozen_report_gives_a_clear_error(tmp_path):
    reports = frozen_reports(tmp_path)
    (reports / "t01.json").write_text("{not json", encoding="utf-8")

    with pytest.raises(DatasetError, match="cannot read frozen report t01.json"):
        load(tmp_path, answered(full_qa_set()), reports_dir=reports)


def test_unreadable_file_gives_a_clear_error(tmp_path):
    path = tmp_path / "topics.json"
    path.write_text("{not json", encoding="utf-8")

    with pytest.raises(DatasetError, match="cannot read topics.json"):
        load_topics(path)
