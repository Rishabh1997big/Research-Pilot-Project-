"""E4: hallucination rate with a scripted judge and fake pages (no network, no keys)."""

import json
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

from app.agents.research.prompts import FAILED_TEXT, NO_INFO_TEXT, SKIPPED_TEXT
from eval.judge import Judge
from eval.metrics.citations import PageText, UrlChecker, citation_validity
from eval.metrics.grounding import hallucination_rate

SOURCES = [{"id": n, "url": f"https://site{n}.example/page", "title": f"S{n}", "status": "verified"} for n in (1, 2, 3)]
E3_YES = '{"verdict": "yes", "reason": "The page states it."}'
SUPPORTED = '{"verdict": "supported", "reason": "Both pages together state it."}'


def report(*texts: str) -> dict:
    sections = [{"section_id": f"s{i}", "index": i, "title": f"T{i}", "text": t} for i, t in enumerate(texts, 1)]
    return {"report_id": "r1", "topic": "Test", "sections": sections, "sources": SOURCES}


def ten_claims() -> dict:
    claims = " ".join(f"Claim number {n} is about item {n} [{1 + n % 3}]." for n in range(1, 11))
    return report(claims)


class RuleModel:
    """Answers by rule: the first needle found in the prompt picks the reply; otherwise a 'fully supported' reply
    in the format the prompt asks for. Records every prompt."""

    def __init__(self, rules: dict[str, str] | None = None) -> None:
        self.rules = rules or {}
        self.prompts: list[str] = []

    def invoke(self, messages, config=None, **kwargs):
        prompt = str(messages[0].content)
        self.prompts.append(prompt)
        for needle, reply in self.rules.items():
            if needle in prompt:
                return AIMessage(content=reply)
        return AIMessage(content=SUPPORTED if "claim-grounding" in prompt or "Claim:" in prompt else E3_YES)


def all_pages(missing: tuple[int, ...] = ()):
    def find(url: str):
        n = int(url.split("site")[1].split(".")[0])
        return None if n in missing else PageText(f"Page {n} text.", "research_cache")

    return find


@pytest.fixture
def make_judge(tmp_path):
    def build(model):
        return Judge(llm=model, model_name="fake/judge", cache_dir=tmp_path / "judge", calls_per_minute=0)

    return build


def test_every_claim_supported_gives_zero(make_judge):
    result = hallucination_rate(ten_claims(), all_pages(), make_judge(RuleModel()))

    assert result.rate == 0.0
    assert result.counts["claims"] == 10 == result.counts["supported"]
    assert result.unsupported == [] and result.counts["uncited"] == 0
    assert result.judge_model == "fake/judge"
    assert result.prompt_versions == {
        "citation_support": "citation-support-v1",
        "claim_grounding": "claim-grounding-v1",
    }


def test_two_unsupported_of_ten_gives_point_two(make_judge):
    no = '{"verdict": "no", "reason": "The page does not mention it."}'
    model = RuleModel({"Claim number 3 is": no, "Claim number 7 is": no})
    result = hallucination_rate(ten_claims(), all_pages(), make_judge(model))

    assert result.rate == 0.2
    assert sorted(c.claim for c in result.unsupported) == ["Claim number 3 is about item 3.",
                                                           "Claim number 7 is about item 7."]  # fmt: skip
    assert all(c.reason == "The page does not mention it." for c in result.unsupported)


def test_partly_is_reported_apart_and_not_unsupported(make_judge):
    partial = '{"verdict": "partial", "reason": "Only part of it is on the page."}'
    result = hallucination_rate(ten_claims(), all_pages(), make_judge(RuleModel({"Claim number 5 is": partial})))

    assert result.rate == 0.0
    assert result.counts["partly"] == 1 and result.counts["unsupported"] == 0
    assert next(c for c in result.claims if c.status == "partly").claim == "Claim number 5 is about item 5."


def test_a_claim_citing_several_sources_is_judged_against_all_pages_together(make_judge):
    unsupported = '{"verdict": "unsupported", "reason": "Neither page says it."}'
    model = RuleModel({"joint claim": unsupported})
    result = hallucination_rate(report("A joint claim about two things [1, 3]."), all_pages(), make_judge(model))

    claim = result.claims[0]
    assert claim.source_ids == [1, 3] and claim.pages_used == [1, 3]
    assert claim.prompt_version == "claim-grounding-v1" and claim.status == "unsupported"
    assert "Page 1 text." in model.prompts[0] and "Page 3 text." in model.prompts[0]  # one call, both pages
    assert len(model.prompts) == 1 and result.rate == 1.0


def test_uncited_sentences_are_counted(make_judge):
    text = "A cited claim [1]. An uncited claim with no marker. Another cited one [2]. One more without."
    result = hallucination_rate(report(text), all_pages(), make_judge(RuleModel()))

    assert result.counts["claims"] == 2 and result.counts["uncited"] == 2 and result.counts["sentences"] == 4
    assert [u["sentence"] for u in result.uncited] == ["An uncited claim with no marker.", "One more without."]
    assert result.rate == 0.0  # uncited sentences are not claims


def test_empty_sections_have_no_claims(make_judge):
    model = RuleModel()
    result = hallucination_rate(report(NO_INFO_TEXT, "A real claim [1].", FAILED_TEXT, SKIPPED_TEXT, ""), all_pages(),
                                make_judge(model))  # fmt: skip

    assert result.counts["claims"] == 1 and result.counts["uncited"] == 0 and result.counts["sentences"] == 1
    assert len(model.prompts) == 1


def test_a_judge_failure_gives_null_with_a_reason(make_judge):
    result = hallucination_rate(ten_claims(), all_pages(), make_judge(RuleModel({"Claim number 4 is": "no json"})))

    failed = next(c for c in result.claims if c.status == "error")
    assert failed.verdict is None and "invalid answer" in failed.reason
    assert result.counts["error"] == 1 and len(result.errors) == 1
    assert result.rate == 0.0  # left out of the rate: 0 unsupported of the 9 judged


def test_a_claim_with_no_page_text_is_counted_apart(make_judge):
    model = RuleModel()
    result = hallucination_rate(ten_claims(), all_pages(missing=(2,)), make_judge(model))

    no_page = [c for c in result.claims if c.status == "no_page"]
    assert no_page and all(c.source_ids == [2] and c.pages_missing == [2] for c in no_page)
    assert result.counts["no_page"] == len(no_page) and len(model.prompts) == 10 - len(no_page)
    assert result.rate == 0.0


def test_a_missing_page_among_several_is_noted_in_the_reason(make_judge):
    result = hallucination_rate(report("A joint claim [1, 2]."), all_pages(missing=(2,)), make_judge(RuleModel()))

    claim = result.claims[0]
    assert claim.pages_used == [1] and claim.pages_missing == [2]
    assert claim.status == "supported" and "no page text for [2]" in claim.reason


def test_a_single_source_claim_reuses_the_e3_answer(make_judge, tmp_path):
    fixture = Path(__file__).resolve().parents[1] / "eval" / "fixtures" / "reports" / "synthetic-ev-2w.json"
    data = json.loads(fixture.read_text(encoding="utf-8"))
    pages = lambda url: PageText(f"Text of {url}.", "research_cache")  # noqa: E731

    first = RuleModel()
    citation_validity(data, pages, make_judge(first), check=UrlChecker(lambda url: "ok", tmp_path / "urls"))
    second = RuleModel()
    result = hallucination_rate(data, pages, make_judge(second))

    single = [c for c in result.claims if len(c.source_ids) == 1]
    several = [c for c in result.claims if len(c.source_ids) > 1]
    assert single and several
    assert all(c.prompt_version == "citation-support-v1" and c.status == "supported" for c in single)
    assert len(second.prompts) == len(several)  # only the multi-source claims needed a new AI call
