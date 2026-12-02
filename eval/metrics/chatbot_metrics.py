"""E6 (B3): chat quality: faithfulness, answer relevancy, context precision and context recall.

    result = chat_quality(outcomes, references, judge, embeddings=local_embedder)          # RAGAS (default)
    result = chat_quality(outcomes, references, judge, backend="judge")                    # the E1 judge

Inputs: the Outcomes from eval/chatbot_runner.py (each keeps the answer and the excerpts the AI saw) and a Reference
per question id: expected_answer and expected_sections for the topic questions (E2, eval/qa_set.json),
expected_facts for the fixture questions (eval/fixtures/questions/).

Which questions are scored: answered questions with a reference. Refused questions are NOT scored: questions that
must be refused, and answers that refused (a wrongly refused question keeps the existing wrong-refusal number in
chatbot_runner.summarize). Questions with no reference, or whose run failed, are counted apart.

Backends (the result says which one ran, with its version):
- "ragas": RAGAS 0.4.4 (optional "eval" group in pyproject.toml), metrics Faithfulness, ResponseRelevancy
  (strictness 1: behind a cache, extra generations would be identical), LLMContextPrecisionWithReference and
  LLMContextRecall. RAGAS gets the team AI layer through its LangChain wrapper: a chat model whose every call goes
  through the E1 judge (Judge.complete: cache, call cap, pacing, model check), and the chat's own local embedding
  model for answer relevancy. A row RAGAS cannot score (NaN) is null with a reason; the others still score.
- "judge": the same four metrics from ONE E1 judge call per question (prompt chat-quality-v1): the judge lists the
  answer's statements (supported by the excerpts?), which excerpts are relevant, and the reference's statements
  (found in the excerpts?); the code computes faithfulness = supported / statements, context precision = RAGAS's
  rank-weighted average precision, context recall = found / reference statements, answer relevancy = (1..5 - 1) / 4.
  Used when RAGAS is not installed (it is optional) or cannot use the team AI layer.
JudgeLimitReached is never swallowed: the run saves and stops.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import BaseModel, ConfigDict, Field

from eval.judge import Judge, JudgeLimitReached
from eval.prompts import CHAT_QUALITY

METRICS = ("faithfulness", "answer_relevancy", "context_precision", "context_recall")
RAGAS_NAMES = {  # RAGAS result column -> our metric name
    "faithfulness": "faithfulness",
    "answer_relevancy": "answer_relevancy",
    "llm_context_precision_with_reference": "context_precision",
    "context_recall": "context_recall",
}
RAGAS_VERSION = "0.4.4"
Backend = Literal["ragas", "judge"]


@dataclass(frozen=True)
class Reference:
    expected_answer: str | None = None
    expected_facts: tuple[str, ...] = ()
    expected_sections: tuple[str, ...] = ()

    @property
    def text(self) -> str:
        return (self.expected_answer or "").strip() or "; ".join(self.expected_facts)


def references_from_qa(items: Iterable[Any]) -> dict[str, Reference]:
    """References for the topic questions (eval.datasets.QAItem): answerable questions with an expected answer."""
    return {
        q.id: Reference(q.expected_answer, (), tuple(q.expected_sections))
        for q in items
        if q.answerable and (q.expected_answer or "").strip()
    }


def references_from_questions(questions: Iterable[Any]) -> dict[str, Reference]:
    """References for the fixture questions (eval.chatbot_runner.Question): those with expected facts."""
    return {
        q.id: Reference(None, tuple(q.expected_facts), tuple(q.expected_sections))
        for q in questions
        if q.expected_facts and not q.must_refuse
    }


class QuestionScore(BaseModel):
    id: str
    type: str
    scores: dict[str, float | None]
    error: str | None = None  # why the scores are null


class ChatQuality(BaseModel):
    backend: Backend
    version: str  # RAGAS version or the judge prompt version
    judge_model: str
    questions: list[QuestionScore]
    averages: dict[str, float | None]
    per_type: dict[str, dict[str, float | None]]
    counts: dict[str, int]  # scored, must_refuse, refused, no_reference, run_failed
    errors: list[str] = Field(default_factory=list)


@dataclass
class Sample:
    id: str
    type: str
    user_input: str
    response: str
    retrieved_contexts: list[str]
    reference: str
    extra: dict[str, Any] = field(default_factory=dict)

    def ragas_row(self) -> dict[str, Any]:
        return {"user_input": self.user_input, "response": self.response,
                "retrieved_contexts": self.retrieved_contexts, "reference": self.reference}  # fmt: skip


Runner = Callable[[list[Sample], Judge, Any], list[dict[str, float | None]]]


def chat_quality(
    outcomes: Sequence[Any],
    references: dict[str, Reference],
    judge: Judge,
    embeddings: Any = None,
    backend: Backend = "ragas",
    runner: Runner | None = None,
) -> ChatQuality:
    counts = {"scored": 0, "must_refuse": 0, "refused": 0, "no_reference": 0, "run_failed": 0}
    samples: list[Sample] = []
    for o in outcomes:
        if o.must_refuse:
            counts["must_refuse"] += 1
        elif o.error:
            counts["run_failed"] += 1
        elif o.refused:
            counts["refused"] += 1
        elif o.id not in references or not references[o.id].text:
            counts["no_reference"] += 1
        else:
            samples.append(Sample(o.id, o.type, o.question, o.answer, list(o.contexts), references[o.id].text))

    if backend == "ragas":
        rows = (runner or run_ragas)(samples, judge, embeddings) if samples else []
        version = RAGAS_VERSION
    else:
        rows = [judge_scores(s, judge) for s in samples]
        version = CHAT_QUALITY.version

    questions: list[QuestionScore] = []
    for sample, row in zip(samples, rows, strict=True):
        error = row.pop("_error", None) if isinstance(row, dict) else None
        scores = {m: _clean(row.get(m)) for m in METRICS}
        if error is None and all(v is None for v in scores.values()):
            error = f"{backend} could not score this question"
        questions.append(QuestionScore(id=sample.id, type=sample.type, scores=scores, error=error))
    counts["scored"] = sum(1 for q in questions if any(v is not None for v in q.scores.values()))
    types = sorted({q.type for q in questions})
    return ChatQuality(
        backend=backend,
        version=version,
        judge_model=judge.model_name,
        questions=questions,
        averages=_averages(questions),
        per_type={t: _averages([q for q in questions if q.type == t]) for t in types},
        counts=counts,
        errors=[f"{q.id}: {q.error}" for q in questions if q.error],
    )


def _clean(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, 4) if math.isfinite(number) else None  # RAGAS gives NaN for rows it cannot score


def _averages(questions: list[QuestionScore]) -> dict[str, float | None]:
    result: dict[str, float | None] = {}
    for metric in METRICS:
        values = [q.scores[metric] for q in questions if q.scores.get(metric) is not None]
        result[metric] = round(sum(values) / len(values), 4) if values else None
    return result


# ---- RAGAS backend ----


class JudgeChatModel(BaseChatModel):
    """A LangChain chat model for RAGAS whose every call goes through the E1 judge (cache, cap, pacing)."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    judge: Any
    kind: str = "ragas"
    prompt_version: str = f"ragas-{RAGAS_VERSION}"
    limit_hit: bool = False

    @property
    def _llm_type(self) -> str:
        return "eval-judge"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        prompt = "\n\n".join(f"[{m.type}]\n{m.content}" for m in messages)
        try:
            text = self.judge.complete(self.kind, self.prompt_version, prompt)
        except JudgeLimitReached:
            self.limit_hit = True  # RAGAS turns exceptions into NaN; chat_quality re-raises after it returns
            raise
        if text is None:
            raise RuntimeError(self.judge.last_error or "no judge answer")
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=text))])


def run_ragas(samples: list[Sample], judge: Judge, embeddings: Any) -> list[dict[str, float | None]]:
    """Score the samples with RAGAS (needs the optional "eval" group: uv sync --group eval)."""
    try:
        from ragas import EvaluationDataset, RunConfig, evaluate
        from ragas.metrics import Faithfulness, LLMContextPrecisionWithReference, LLMContextRecall, ResponseRelevancy
    except ImportError as exc:  # pragma: no cover - depends on the optional group
        raise RuntimeError("RAGAS is not installed: run `uv sync --group eval`, or use backend='judge'") from exc
    llm = JudgeChatModel(judge=judge)
    result = evaluate(
        EvaluationDataset.from_list([s.ragas_row() for s in samples]),
        metrics=[
            Faithfulness(), ResponseRelevancy(strictness=1), LLMContextPrecisionWithReference(), LLMContextRecall()
        ],
        llm=llm,
        embeddings=embeddings,
        run_config=RunConfig(max_workers=2, max_retries=1),
        raise_exceptions=False,
        show_progress=False,
    )
    if llm.limit_hit:
        raise JudgeLimitReached("Judge call cap reached during RAGAS; save the run and resume later")
    rows = []
    for record in result.to_pandas().to_dict("records"):
        rows.append({ours: record.get(theirs) for theirs, ours in RAGAS_NAMES.items()})
    return rows


# ---- judge backend ----


class Statement(BaseModel):
    statement: str
    supported: bool = False
    in_excerpts: bool = False


class ChatQualityAnswer(BaseModel):
    answer_statements: list[Statement]
    excerpt_relevant: list[bool]
    reference_statements: list[Statement]
    relevancy: int = Field(ge=1, le=5)
    reason: str = ""


def average_precision(relevant: list[bool]) -> float | None:
    """RAGAS context precision: the mean of precision@k over the ranks k that hold a relevant excerpt."""
    hits, total = 0, 0.0
    for k, ok in enumerate(relevant, 1):
        if ok:
            hits += 1
            total += hits / k
    return round(total / hits, 4) if hits else (0.0 if relevant else None)


def judge_scores(sample: Sample, judge: Judge) -> dict[str, float | None]:
    excerpts = "\n\n".join(f"[{i}] {text}" for i, text in enumerate(sample.retrieved_contexts, 1)) or "(none)"
    prompt = CHAT_QUALITY.render(question=sample.user_input, answer=sample.response, excerpts=excerpts,
                                 reference=sample.reference)  # fmt: skip
    answer = judge.ask(CHAT_QUALITY.kind, CHAT_QUALITY.version, prompt, ChatQualityAnswer)
    if answer is None:
        return {"_error": judge.last_error or "no valid judge answer"}
    relevant = answer.excerpt_relevant[: len(sample.retrieved_contexts)]
    statements, reference = answer.answer_statements, answer.reference_statements
    return {
        "faithfulness": round(sum(s.supported for s in statements) / len(statements), 4) if statements else None,
        "answer_relevancy": round((answer.relevancy - 1) / 4, 4),
        "context_precision": average_precision(relevant),
        "context_recall": round(sum(s.in_excerpts for s in reference) / len(reference), 4) if reference else None,
    }
