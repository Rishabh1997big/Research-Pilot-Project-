"""E6 (B3): chat quality, judge backend (scripted judge) and RAGAS backend (a stand-in ragas module); no network."""

from __future__ import annotations

import json
import sys
import types

import pytest

from eval.metrics.chatbot_metrics import _average_precision, chat_quality, samples_from
from tests.eval.fakes import RuleModel, ScriptedModel
from tests.eval.helpers import judge


def outcome(qid="q1", kind="answerable", **changes) -> dict:
    data = {"id": qid, "type": kind, "question": "Who leads the market?", "answer": "TVS leads with 24%.",
            "contexts": ["TVS held 24.4%.", "Weather in Pune.", "Bajaj 20.6%."], "refused": False,
            "must_refuse": False, "error": None}  # fmt: skip
    return data | changes


def answer(claims=(True, True), relevancy=5, useful=(True, False, True), statements=(True, False)) -> str:
    return json.dumps({
        "answer_claims": [{"claim": f"c{n}", "supported": s} for n, s in enumerate(claims)],
        "relevancy": relevancy,
        "excerpts": [{"n": n, "useful": u} for n, u in enumerate(useful, start=1)],
        "reference_statements": [{"statement": f"r{n}", "in_excerpts": s} for n, s in enumerate(statements)],
    })  # fmt: skip


def test_refused_failed_and_must_refuse_questions_are_left_out():
    rows = [outcome("a"), outcome("b", refused=True), outcome("c", must_refuse=True), outcome("d", error="Boom"),
            outcome("e", answer="  ")]  # fmt: skip
    samples = samples_from(rows, {"a": "TVS leads."})
    assert [s.id for s in samples] == ["a"] and samples[0].reference == "TVS leads."


def test_the_four_scores_from_one_cached_judge_call(tmp_path):
    model = ScriptedModel(replies=[answer(claims=(True, False))])
    samples = samples_from([outcome()], {"q1": "TVS leads with 24.4%. Bajaj is second."})
    result = chat_quality(samples, judge=judge(model, tmp_path))
    scores = result["questions"][0]["scores"]
    assert scores == {"faithfulness": 0.5, "answer_relevancy": 1.0, "context_precision": round((1 + 2 / 3) / 2, 4),
                      "context_recall": 0.5}  # fmt: skip
    assert len(model.calls) == 1
    prompt = model.calls[0][-1].content
    assert (
        "Reference answer: <<<TVS leads with 24.4%. Bajaj is second.>>>" in prompt and "2. Weather in Pune." in prompt
    )
    chat_quality(
        samples_from([outcome()], {"q1": "TVS leads with 24.4%. Bajaj is second."}), judge=judge(model, tmp_path)
    )
    assert len(model.calls) == 1  # a re-run is a cache hit


def test_without_a_reference_recall_is_null_with_a_reason(tmp_path):
    result = chat_quality(
        samples_from([outcome()], {}), judge=judge(ScriptedModel(replies=[answer(statements=())]), tmp_path)
    )
    q = result["questions"][0]
    assert q["scores"]["context_recall"] is None and q["reasons"]["context_recall"] == "no reference answer"
    assert result["overall"]["context_recall"] is None and result["overall"]["faithfulness"] == 1.0


def test_a_judge_failure_on_one_question_leaves_the_others(tmp_path):
    model = ScriptedModel(replies=[answer(), "broken", "still broken"])  # q1 fine; q2 invalid twice
    rows = [outcome("q1"), outcome("q2", question="Bad?")]
    result = chat_quality(samples_from(rows, {}), judge=judge(model, tmp_path))
    good, bad = result["questions"]
    assert good["scores"]["faithfulness"] == 1.0
    assert bad["scores"]["faithfulness"] is None and bad["reasons"]["faithfulness"] == "judge: invalid answer"
    assert result["overall"]["questions"] == 2 and result["overall"]["faithfulness"] == 1.0


def test_averages_per_question_type(tmp_path):
    rows = [outcome("q1", "answerable"), outcome("q2", "followup", answer="Bajaj is second.")]

    def rule(prompt):
        return answer(claims=(False,)) if "Bajaj is second" in prompt.split("Answer:")[1][:40] else answer()

    result = chat_quality(samples_from(rows, {}), judge=judge(RuleModel(rule=rule), tmp_path))
    assert (
        result["by_type"]["answerable"]["faithfulness"] == 1.0 and result["by_type"]["followup"]["faithfulness"] == 0.0
    )
    assert result["overall"]["faithfulness"] == 0.5


def test_average_precision_rewards_useful_excerpts_first():
    assert _average_precision([True, True, False]) == 1.0
    assert _average_precision([False, True]) == 0.5
    assert _average_precision([False, False]) == 0.0


def test_an_unknown_backend_is_refused():
    with pytest.raises(ValueError):
        chat_quality([], backend="magic")


def test_the_ragas_backend_passes_the_right_fields(monkeypatch):
    seen = {}

    class Frame:
        def __init__(self, rows):
            self.rows = rows
            self.columns = list(rows[0])

        def iterrows(self):
            return enumerate(self.rows)

    class Result:
        def __init__(self, rows):
            self.rows = rows

        def to_pandas(self):
            return Frame(self.rows)

    def evaluate(dataset, metrics, llm, embeddings, show_progress, raise_exceptions):
        seen.setdefault("calls", []).append({"samples": dataset.samples, "metrics": [m.name for m in metrics],
                                             "llm": llm.inner, "emb": embeddings.inner})  # fmt: skip
        full = len(metrics) == 4
        extra = {"llm_context_precision_with_reference": 0.7, "context_recall": float("nan")} if full else {}
        return Result([{"faithfulness": 0.9, "answer_relevancy": 0.8, **extra} for _ in dataset.samples])

    def metric(name):
        return type(name, (), {"name": name})

    ragas = types.ModuleType("ragas")
    ragas.evaluate = evaluate
    ragas.EvaluationDataset = lambda samples: types.SimpleNamespace(samples=samples)
    ragas.SingleTurnSample = lambda **kw: kw
    llms, embs, metrics = (
        types.ModuleType("ragas.llms"),
        types.ModuleType("ragas.embeddings"),
        types.ModuleType("ragas.metrics"),
    )
    llms.LangchainLLMWrapper = lambda inner: types.SimpleNamespace(inner=inner)
    embs.LangchainEmbeddingsWrapper = lambda inner: types.SimpleNamespace(inner=inner)
    for name in ("Faithfulness", "ResponseRelevancy", "LLMContextPrecisionWithReference", "LLMContextRecall"):
        setattr(metrics, name, metric(name))
    monkeypatch.setitem(sys.modules, "ragas", ragas)
    monkeypatch.setitem(sys.modules, "ragas.llms", llms)
    monkeypatch.setitem(sys.modules, "ragas.embeddings", embs)
    monkeypatch.setitem(sys.modules, "ragas.metrics", metrics)

    samples = samples_from([outcome("q1"), outcome("q2")], {"q1": "TVS leads."})
    result = chat_quality(samples, backend="ragas", llm="LLM", embeddings="EMB")
    with_ref, without_ref = seen["calls"]
    expected = {"user_input": "Who leads the market?", "response": "TVS leads with 24%.",
                "retrieved_contexts": outcome()["contexts"], "reference": "TVS leads."}  # fmt: skip
    assert with_ref["samples"] == [expected]
    assert len(with_ref["metrics"]) == 4 and len(without_ref["metrics"]) == 2
    assert with_ref["llm"] == "LLM" and with_ref["emb"] == "EMB"
    q1, q2 = result["questions"]
    assert q1["scores"] == {
        "faithfulness": 0.9,
        "answer_relevancy": 0.8,
        "context_precision": 0.7,
        "context_recall": None,
    }
    assert q1["reasons"]["context_recall"] == "RAGAS could not score it"
    assert q2["scores"]["context_precision"] is None and q2["reasons"]["context_precision"] == "no reference answer"
