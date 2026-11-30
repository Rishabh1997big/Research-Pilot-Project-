"""E4 (B2): hallucination rate, the share of claims that none of their cited pages supports.

    cites = citation_validity(report, judge, pages, check)        # E3 (the AI calls happen there, cached)
    result = hallucination_rate(report, cites)                    # no AI call
    result["rate"]           # unsupported claims / judged claims
    result["unsupported"]    # the claims, with their sources and the judge's reasons

A claim is a report sentence with at least one [n] citation. It is SUPPORTED when at least one page it cites says
"yes" for it, PARTLY when the best answer is "partial", UNSUPPORTED when every cited page it could be judged against
says "no", and UNKNOWN when none of its pages could be judged (no page text, or no usable judge answer). Partly
supported claims are reported apart and are not counted as hallucinations. Sentences in written sections with no
citation at all are counted as "uncited" (the report rules say every claim is cited, so this should be 0). Empty
sections (the fixed texts) have no claims.

The verdicts are E3's, one per (sentence, page), so each page is judged once for both metrics.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from eval.metrics.report_metrics import cited_numbers, plain_text, sentences

FIXED_STARTS = ("No reliable information found", "This section could not be written", "This section was not researched")
RANK = {"yes": 2, "partial": 1, "no": 0}

__all__ = ["hallucination_rate"]


def hallucination_rate(report: dict[str, Any], citation_result: dict[str, Any]) -> dict[str, Any]:
    verdicts: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in citation_result.get("rows", []):
        verdicts[(row["section_id"], row["sentence"])].append(row)
    known = {int(s["id"]) for s in report.get("sources", [])}
    counts = {"supported": 0, "partly": 0, "unsupported": 0, "unknown": 0, "uncited": 0}
    unsupported: list[dict[str, Any]] = []
    for section in report.get("sections", []):
        text = section.get("text", "")
        if text.strip().startswith(FIXED_STARTS):
            continue
        for sentence in sentences(text):
            ids = [n for n in dict.fromkeys(cited_numbers(sentence)) if n in known]
            if not ids:
                if plain_text(sentence).strip():
                    counts["uncited"] += 1
                continue
            rows = verdicts.get((section.get("section_id", ""), plain_text(sentence)), [])
            judged = [r for r in rows if r.get("verdict") in RANK]
            if not judged:
                counts["unknown"] += 1
                continue
            best = max(RANK[r["verdict"]] for r in judged)
            label = {2: "supported", 1: "partly", 0: "unsupported"}[best]
            counts[label] += 1
            if label == "unsupported":
                unsupported.append(
                    {"section_id": section.get("section_id", ""), "sentence": plain_text(sentence), "sources": ids,
                     "reasons": [r.get("reason", "") for r in judged]}
                )  # fmt: skip
    judged_claims = counts["supported"] + counts["partly"] + counts["unsupported"]
    return {
        "rate": round(counts["unsupported"] / judged_claims, 4) if judged_claims else None,
        "claims": judged_claims + counts["unknown"],
        "judged_claims": judged_claims,
        **counts,
        "unsupported_claims": unsupported,
    }
