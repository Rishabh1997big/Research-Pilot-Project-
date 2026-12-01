"""E6: chat quality, with RAGAS mocked and a scripted judge (no network, no keys)."""

import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from eval.chatbot_runner import Outcome
from eval.judge import Judge, JudgeLimitReached
from eval.metrics import chatbot_metrics as cm
from eval.metrics.chatbot_metrics import (
    JudgeChatModel,
    Reference,
    average_precision,
    chat_quality,
    references_from_qa,
)


def outcome(qid, type_="answerable", answer="Sales rose to 1.24 million.", refused=False, must_refuse=False,
            error=None, contexts=("Sales rose to 1.24 million in 2025.", "Unrelated text.")) -> Outcome:  # fmt: skip
    return Outcome(id=qid, type=type_, question=f"Question {qid}?", answer=answer, refused=refused,
                   source_sections=["s1"], contexts=list(contexts), hit=True, facts_in_context=None,
                   facts_in_answer=None, latency_ms=10.0, must_refuse=must_refuse, error=error)  # fmt: skip


OUTCOMES = [
    outcome("q1"),
    outcome("q2", type_="tricky"),
    outcome("q3", type_="must_refuse", must_refuse=True, refused=True, answer="This is not in the report."),
    outcome("q4", refused=True, answer="This is not in the report."),  # wrongly refused: kept out of RAGAS
    outcome("q5"),  # no reference
    outcome("q6", error="boom"),
]
REFS = {"q1": Reference("Sales rose to 1.24 million in 2025."), "q2": Reference(None, ("1.24 million", "2025")),
        "q3": Reference("x"), "q4": Reference("y"), "q6": Reference("z")}  # fmt: skip


@pytest.fixture
def judge(tmp_path):
    def build(model=None, **kwargs):
        return Judge(llm=model or Scripted(), model_name="fake/judge", cache_dir=tmp_path / "judge",
                     calls_per_minute=0, **kwargs)  # fmt: skip

    return build


class Scripted:
    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)
        self.calls = 0

    def invoke(self, messages, config=None, **kwargs):
        self.calls += 1
        return AIMessage(content=self.replies.pop(0) if self.replies else "plain text")


class FakeRunner:
    """Stands in for RAGAS: records the samples and returns scripted rows."""

    def __init__(self, rows=None) -> None:
        self.rows = rows
        self.samples = None

    def __call__(self, samples, judge, embeddings):
        self.samples = samples
        if self.rows is not None:
            return self.rows
        return [{"faithfulness": 1.0, "answer_relevancy": 0.8, "context_precision": 0.5, "context_recall": 1.0}
                for _ in samples]  # fmt: skip


def test_the_wrapper_passes_the_right_fields_to_ragas(judge):
    runner = FakeRunner()
    chat_quality(OUTCOMES, REFS, judge(), embeddings="local-embedder", runner=runner)

    rows = [s.ragas_row() for s in runner.samples]
    assert [s.id for s in runner.samples] == ["q1", "q2"]
    assert rows[0] == {"user_input": "Question q1?", "response": "Sales rose to 1.24 million.",
                       "retrieved_contexts": ["Sales rose to 1.24 million in 2025.", "Unrelated text."],
                       "reference": "Sales rose to 1.24 million in 2025."}  # fmt: skip
    assert rows[1]["reference"] == "1.24 million; 2025"  # expected facts when there is no expected answer


def test_refused_and_unscorable_questions_are_left_out_and_counted(judge):
    result = chat_quality(OUTCOMES, REFS, judge(), runner=FakeRunner())

    assert [q.id for q in result.questions] == ["q1", "q2"]
    assert result.counts == {"scored": 2, "must_refuse": 1, "refused": 1, "no_reference": 1, "run_failed": 1}
    assert result.backend == "ragas" and result.version == "0.4.4" and result.judge_model == "fake/judge"


def test_averages_overall_and_per_type(judge):
    rows = [{"faithfulness": 1.0, "answer_relevancy": 0.6, "context_precision": 1.0, "context_recall": 0.5},
            {"faithfulness": 0.5, "answer_relevancy": 1.0, "context_precision": 0.0, "context_recall": 1.0}]
    outcomes = [outcome("q1"), outcome("q2", type_="tricky"), outcome("q7")]
    refs = {"q1": Reference("a"), "q2": Reference("b"), "q7": Reference("c")}
    rows.append({"faithfulness": 0.0, "answer_relevancy": 0.2, "context_precision": 0.5, "context_recall": 0.0})
    result = chat_quality(outcomes, refs, judge(), runner=FakeRunner(rows))

    assert result.averages == {"faithfulness": 0.5, "answer_relevancy": 0.6, "context_precision": 0.5,
                               "context_recall": 0.5}  # fmt: skip
    assert result.per_type["answerable"]["faithfulness"] == 0.5  # q1 and q7
    assert result.per_type["tricky"] == {"faithfulness": 0.5, "answer_relevancy": 1.0, "context_precision": 0.0,
                                         "context_recall": 1.0}  # fmt: skip


def test_a_failure_on_one_question_gives_null_and_the_rest_still_score(judge):
    nan = float("nan")
    rows = [{"faithfulness": nan, "answer_relevancy": nan, "context_precision": nan, "context_recall": nan},
            {"faithfulness": 1.0, "answer_relevancy": 1.0, "context_precision": 1.0, "context_recall": nan}]
    result = chat_quality(OUTCOMES, REFS, judge(), runner=FakeRunner(rows))

    first, second = result.questions
    assert all(v is None for v in first.scores.values()) and "could not score" in first.error
    assert second.scores["faithfulness"] == 1.0 and second.scores["context_recall"] is None
    assert result.averages["faithfulness"] == 1.0 and result.averages["context_recall"] is None
    assert result.counts["scored"] == 1 and len(result.errors) == 1


def test_the_ragas_model_goes_through_the_judge_cache_and_cap(judge):
    model = Scripted("first answer")
    j = judge(model, max_calls=1)
    ragas_llm = JudgeChatModel(judge=j)

    assert ragas_llm.invoke([HumanMessage("a RAGAS prompt")]).content == "first answer"
    assert ragas_llm.invoke([HumanMessage("a RAGAS prompt")]).content == "first answer"  # cached: no new call
    assert model.calls == 1 and j.stats.cache_hits == 1
    with pytest.raises(JudgeLimitReached):
        ragas_llm.invoke([HumanMessage("another prompt")])  # the cap is reached
    assert ragas_llm.limit_hit is True


def test_a_cap_hit_inside_ragas_is_not_swallowed(judge, monkeypatch):
    def runner_that_hits_the_cap(samples, j, embeddings):
        raise JudgeLimitReached("cap")

    with pytest.raises(JudgeLimitReached):
        chat_quality(OUTCOMES, REFS, judge(), runner=runner_that_hits_the_cap)


def test_the_judge_backend_computes_the_four_metrics(judge):
    reply = json.dumps({
        "answer_statements": [{"statement": "a", "supported": True}, {"statement": "b", "supported": False}],
        "excerpt_relevant": [False, True],
        "reference_statements": [{"statement": "c", "in_excerpts": True}, {"statement": "d", "in_excerpts": True},
                                 {"statement": "e", "in_excerpts": False}, {"statement": "f", "in_excerpts": True}],
        "relevancy": 4, "reason": "half of it is unsupported",
    })  # fmt: skip
    result = chat_quality([outcome("q1")], {"q1": Reference("ref")}, judge(Scripted(reply)), backend="judge")

    assert result.backend == "judge" and result.version == "chat-quality-v1"
    assert result.questions[0].scores == {"faithfulness": 0.5, "answer_relevancy": 0.75, "context_precision": 0.5,
                                          "context_recall": 0.75}  # fmt: skip


def test_the_judge_backend_fails_soft(judge):
    result = chat_quality([outcome("q1")], {"q1": Reference("ref")}, judge(Scripted("x", "y")), backend="judge")

    assert all(v is None for v in result.questions[0].scores.values())
    assert "invalid answer" in result.questions[0].error


@pytest.mark.parametrize(
    ("relevant", "expected"),
    [([True, True], 1.0), ([False, True], 0.5), ([True, False, True], round((1 + 2 / 3) / 2, 4)), ([False], 0.0),
     ([], None)],
)
def test_average_precision_matches_ragas(relevant, expected):
    assert average_precision(relevant) == expected


def test_references_from_the_topic_questions():
    from eval.datasets import load_qa_set

    refs = references_from_qa(load_qa_set())
    assert len(refs) == 60 and refs["q02"].expected_sections == ("s2", "s1")
    assert refs["q02"].text.startswith("The PM E-Drive scheme")


def test_ragas_metric_names_are_the_ones_ragas_returns():
    pytest.importorskip("ragas")  # the optional eval group
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        from ragas.metrics import Faithfulness, LLMContextPrecisionWithReference, LLMContextRecall, ResponseRelevancy

    names = {m().name for m in (Faithfulness, ResponseRelevancy, LLMContextPrecisionWithReference, LLMContextRecall)}
    assert names == set(cm.RAGAS_NAMES)
