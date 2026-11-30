"""E4 (B2): hallucination rate, computed from E3's verdicts (no AI call of its own)."""

from __future__ import annotations

import json

from eval.metrics.citations import citation_validity
from eval.metrics.grounding import hallucination_rate
from tests.eval.fakes import RuleModel, ScriptedModel
from tests.eval.helpers import all_yes, judge, numbered, pages, report

PAGES = {1: "Sales rose 40%. Ola leads.", 2: "Sales up 40% in 2025.", 3: "FAME ended in March."}


def grade(tmp_path, rule, texts=None, data=None):
    data = data or report()
    model = RuleModel(rule=rule) if callable(rule) else ScriptedModel(replies=[rule])
    cites = citation_validity(data, judge(model, tmp_path), pages(tmp_path, texts or PAGES), lambda url: "ok")
    calls = len(model.calls)
    result = hallucination_rate(data, cites)
    assert len(model.calls) == calls  # E4 itself makes no AI call
    return result


def by_page(answers: dict[str, str]):
    """A judge answering per page: the first word of the page text picks the verdict."""

    def rule(prompt: str) -> str:
        page = prompt.split("<<<", 1)[1].split(">>>", 1)[0]
        verdict = next((v for k, v in answers.items() if page.startswith(k)), "yes")
        return json.dumps(
            {"verdicts": [{"n": n, "verdict": verdict, "reason": f"{verdict} here"} for n in numbered(prompt)]}
        )

    return rule


def test_every_claim_supported_is_zero(tmp_path):
    result = grade(tmp_path, all_yes)
    assert result["rate"] == 0.0
    # "Sales rose 40% in 2025 [1, 2]", "Ola leads the market [1]", "The FAME subsidy ended in March [3]"; "Prices fell
    # [9]" cites no real source, so it is an uncited sentence
    assert (result["claims"], result["supported"], result["uncited"]) == (3, 3, 1)


def test_one_supporting_page_is_enough(tmp_path):
    result = grade(tmp_path, by_page({"Sales up": "no"}))  # page 2 says no, page 1 says yes for the same sentence
    assert result["supported"] == 3 and result["rate"] == 0.0


def test_unsupported_claims_are_listed_with_reasons(tmp_path):
    result = grade(tmp_path, by_page({"FAME": "no"}))
    assert result["unsupported"] == 1 and result["rate"] == round(1 / 3, 4)
    claim = result["unsupported_claims"][0]
    assert claim["sentence"] == "The FAME subsidy ended in March." and claim["sources"] == [3]
    assert claim["reasons"] == ["no here"]


def test_partly_is_not_a_hallucination(tmp_path):
    result = grade(tmp_path, by_page({"FAME": "partial"}))
    assert (result["partly"], result["unsupported"], result["rate"]) == (1, 0, 0.0)


def test_claims_with_no_page_are_unknown_not_counted(tmp_path):
    result = grade(tmp_path, all_yes, texts={1: PAGES[1], 2: PAGES[2]})
    assert result["unknown"] == 1 and result["judged_claims"] == 2 and result["rate"] == 0.0


def test_nothing_judged_gives_no_rate(tmp_path):
    result = grade(tmp_path, "not json")
    assert result["rate"] is None and result["unknown"] == 3


def test_empty_sections_have_no_claims(tmp_path):
    data = report()
    for section in data["sections"]:
        section["text"] = "No reliable information found for this section."
    result = grade(tmp_path, all_yes, data=data)
    assert result["claims"] == 0 and result["uncited"] == 0 and result["rate"] is None
