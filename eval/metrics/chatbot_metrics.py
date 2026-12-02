"""E6 (B3): chat answer quality: faithfulness, answer relevancy, context precision and context recall.

    samples = samples_from(outcomes, references)                       # from eval/chatbot_runner.py records
    result = chat_quality(samples, backend="judge", judge=Judge())     # default: cheap, cached
    result = chat_quality(samples, backend="ragas", llm=..., embeddings=...)   # the RAGAS library itself
    result["overall"], result["by_type"], result["questions"]

Definitions (the same as RAGAS, https://docs.ragas.io), each between 0 and 1:
- faithfulness: of the claims in the answer, the share supported by the excerpts the chat model was given;
- answer relevancy: how directly and completely the answer addresses the question;
- context precision: whether the useful excerpts were ranked first (average precision over the excerpts that help
  answer the question, judged against the reference answer when there is one);
- context recall: of the statements in the reference answer, the share found in the excerpts (needs a reference).

Two backends:
- "judge" (the default): ONE call per question to the evaluation judge (eval/judge.py), cached, so a re-run costs
  nothing and the free tiers last. RAGAS's own metrics cost about 8 AI calls per question and are not cached.
- "ragas": RAGAS 0.4.4 (`uv sync --extra eval`) with its legacy metrics (Faithfulness, ResponseRelevancy,
  LLMContextPrecisionWithReference, LLMContextRecall), through the team AI layer (LangchainLLMWrapper) and the chat's
  own local embedding model. Used to cross-check the judge on a few questions.
Refused questions are not scored here (refusal recall and wrong refusals come from chatbot_runner.summarize). A
question that cannot be scored gets None with a reason; the others still score.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from eval.judge import Judge
from eval.prompts import CHAT_QUALITY_PROMPT, CHAT_QUALITY_VERSION

METRICS = ("faithfulness", "answer_relevancy", "context_precision", "context_recall")
MAX_CONTEXTS = 8
MAX_CONTEXT_CHARS = 1500

__all__ = ["METRICS", "Sample", "chat_quality", "samples_from"]


@dataclass
class Sample:
    id: str
    type: str
    question: str
    answer: str
    contexts: list[str]
    reference: str | None = None  # the expected answer (topic questions) or the expected facts (fixture questions)
    scores: dict[str, float | None] = field(default_factory=dict)
    reasons: dict[str, str] = field(default_factory=dict)


def samples_from(outcomes: list[dict[str, Any]], references: dict[str, str | None]) -> list[Sample]:
    """The answered questions of chatbot_runner Outcome records (as dicts). Refused, must-refuse and failed questions
    are left out: they are measured by refusal recall and wrong refusals."""
    samples = []
    for o in outcomes:
        if o.get("error") or o.get("refused") or o.get("must_refuse") or not (o.get("answer") or "").strip():
            continue
        samples.append(
            Sample(id=o["id"], type=o.get("type", ""), question=o["question"], answer=o["answer"],
                   contexts=list(o.get("contexts") or []), reference=references.get(o["id"]))
        )  # fmt: skip
    return samples


# ---- the judge backend ----


class Claim(BaseModel):
    model_config = ConfigDict(extra="ignore")

    claim: str = ""
    supported: bool


class ContextUse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    n: int
    useful: bool


class Statement(BaseModel):
    model_config = ConfigDict(extra="ignore")

    statement: str = ""
    in_excerpts: bool


class QualityAnswer(BaseModel):
    model_config = ConfigDict(extra="ignore")

    answer_claims: list[Claim] = Field(default_factory=list)
    relevancy: int = Field(ge=1, le=5)
    excerpts: list[ContextUse] = Field(default_factory=list)
    reference_statements: list[Statement] = Field(default_factory=list)


def _judge_scores(sample: Sample, judge: Judge) -> None:
    contexts = [c[:MAX_CONTEXT_CHARS] for c in sample.contexts[:MAX_CONTEXTS]]
    listing = "\n".join(f"{n}. {_fence(c)}" for n, c in enumerate(contexts, start=1)) or "(no excerpts)"
    prompt = CHAT_QUALITY_PROMPT.format(
        question=_fence(sample.question), answer=_fence(sample.answer), excerpts=listing,
        reference=_fence(sample.reference) if sample.reference else "(none)",
    )  # fmt: skip
    verdict = judge.ask("chat-quality", CHAT_QUALITY_VERSION, prompt, QualityAnswer)
    if verdict.value is None:
        for name in METRICS:
            sample.scores[name] = None
            sample.reasons[name] = f"judge: {verdict.error}"
        return
    v = verdict.value
    claims = v.answer_claims
    sample.scores["faithfulness"] = round(sum(c.supported for c in claims) / len(claims), 4) if claims else None
    if not claims:
        sample.reasons["faithfulness"] = "the answer makes no claim"
    sample.scores["answer_relevancy"] = round((v.relevancy - 1) / 4, 4)
    useful = {c.n: c.useful for c in v.excerpts if 1 <= c.n <= len(contexts)}
    if contexts:
        sample.scores["context_precision"] = _average_precision(
            [useful.get(n, False) for n in range(1, len(contexts) + 1)]
        )
    else:
        sample.scores["context_precision"] = None
        sample.reasons["context_precision"] = "no excerpts"
    if sample.reference and v.reference_statements:
        found = sum(s.in_excerpts for s in v.reference_statements)
        sample.scores["context_recall"] = round(found / len(v.reference_statements), 4)
    else:
        sample.scores["context_recall"] = None
        sample.reasons["context_recall"] = "no reference answer" if not sample.reference else "no reference statements"


def _average_precision(useful: list[bool]) -> float:
    """RAGAS context precision: the mean of precision@k over the positions k that hold a useful excerpt."""
    hits, total = 0, 0.0
    for k, is_useful in enumerate(useful, start=1):
        if is_useful:
            hits += 1
            total += hits / k
    return round(total / hits, 4) if hits else 0.0


# ---- the RAGAS backend ----

RAGAS_COLUMNS = {
    "faithfulness": "faithfulness",
    "answer_relevancy": "answer_relevancy",
    "context_precision": "llm_context_precision_with_reference",
    "context_recall": "context_recall",
}


def _ragas_scores(samples: list[Sample], llm: Any, embeddings: Any) -> None:
    """Score with the RAGAS library (imported here: it is an optional dependency)."""
    import warnings

    from ragas import EvaluationDataset, SingleTurnSample, evaluate
    from ragas.embeddings import LangchainEmbeddingsWrapper
    from ragas.llms import LangchainLLMWrapper
    from ragas.metrics import Faithfulness, LLMContextPrecisionWithReference, LLMContextRecall, ResponseRelevancy

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        ragas_llm, ragas_embeddings = LangchainLLMWrapper(llm), LangchainEmbeddingsWrapper(embeddings)
        groups = [
            ([s for s in samples if s.reference], [Faithfulness(), ResponseRelevancy(),
                                                   LLMContextPrecisionWithReference(), LLMContextRecall()]),
            ([s for s in samples if not s.reference], [Faithfulness(), ResponseRelevancy()]),
        ]  # fmt: skip
        for group, metrics in groups:
            if not group:
                continue
            dataset = EvaluationDataset(
                [SingleTurnSample(user_input=s.question, response=s.answer, retrieved_contexts=s.contexts or [""],
                                  reference=s.reference) for s in group]
            )  # fmt: skip
            frame = evaluate(dataset, metrics=metrics, llm=ragas_llm, embeddings=ragas_embeddings,
                             show_progress=False, raise_exceptions=False).to_pandas()  # fmt: skip
            for sample, (_, row) in zip(group, frame.iterrows(), strict=True):
                for name, column in RAGAS_COLUMNS.items():
                    value = row.get(column) if column in frame.columns else None
                    ok = isinstance(value, (int, float)) and not math.isnan(value)
                    sample.scores[name] = round(float(value), 4) if ok else None
                    if not ok:
                        sample.reasons[name] = (
                            "no reference answer" if not sample.reference else "RAGAS could not score it"
                        )


# ---- both ----


def chat_quality(
    samples: list[Sample],
    *,
    backend: str = "judge",
    judge: Judge | None = None,
    llm: Any = None,
    embeddings: Any = None,
) -> dict[str, Any]:
    if backend == "judge":
        judge = judge or Judge()
        for sample in samples:
            _judge_scores(sample, judge)
    elif backend == "ragas":
        _ragas_scores(samples, llm, embeddings)
    else:
        raise ValueError(f"unknown backend {backend!r}; choose judge or ragas")
    by_type: dict[str, list[Sample]] = defaultdict(list)
    for sample in samples:
        by_type[sample.type].append(sample)
    return {
        "backend": backend,
        "overall": _means(samples),
        "by_type": {kind: _means(group) for kind, group in sorted(by_type.items())},
        "questions": [
            {"id": s.id, "type": s.type, "question": s.question, "scores": s.scores, "reasons": s.reasons}
            for s in samples
        ],
    }


def _means(samples: list[Sample]) -> dict[str, float | int | None]:
    result: dict[str, float | int | None] = {"questions": len(samples)}
    for name in METRICS:
        values = [s.scores.get(name) for s in samples if s.scores.get(name) is not None]
        result[name] = round(sum(values) / len(values), 4) if values else None
    return result


def _fence(text: str) -> str:
    return str(text).replace("<<<", "<< <").replace(">>>", "> >>")
