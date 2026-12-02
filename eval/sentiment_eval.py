"""E11: the analysis agent against careful people: sentiment labels, recommendation support and stability.

    uv run python scripts/sentiment_check.py sheet                 # labelling sheet + reading booklet (no AI)
    uv run python scripts/sentiment_check.py run --name run1       # the analysis on the 30 frozen reports (AI)
    uv run python scripts/sentiment_check.py run --name run2       # again, for stability (AI)
    uv run python scripts/sentiment_check.py judge-recs --name run1   # is every recommendation supported? (AI, cached)
    uv run python scripts/sentiment_check.py pick-recs --name run1    # 20 judge decisions for a person to check
    uv run python scripts/sentiment_check.py report                # eval/sentiment_check.md (no AI)

The test set is the 30 frozen topic reports (eval/fixtures/topic_reports/): they never change, so every number can be
compared over time. Two people label every section, every report as a whole, and 2 sampled sources per report, on
their own, with the five labels and definitions the agent uses (LABEL_DEFINITIONS, the agent's prompt words). Where
they disagree they settle one label ("settled"). Gold = their shared label, or the settled one. Items with only one
person's label, or an unsettled disagreement, are pending and left out of the scores (the report counts them).

Sections with one of the research agent's fixed "no information" texts are left out: the agent labels them
"insufficient" by rule, without AI, so they would only inflate accuracy.

Analysis runs are saved per topic in eval/results/sentiment/<name>/<topic>.json (the Analysis JSON plus the calls
made), so a run never repeats work: --resume is the default. A run whose AI became unavailable is not saved and the
command stops with exit code 2 (free-tier limits): run it again later. The analysis is NOT cached at the AI level, so
two runs of the same reports measure stability (labels that change between runs).

Recommendation support uses the evaluation's judge (eval/judge.py: cached, temperature 0) with the prompt
RECOMMENDATION_PROMPT; pick-recs copies a seeded sample of its decisions into the sheet for a person to check, like E8.
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from eval.config import EVAL_DIR
from eval.datasets import frozen_report, load_topics
from eval.metrics.sentiment import LABELS, changed_share, cohen_kappa, label_scores
from eval.prompts import RECOMMENDATION_PROMPT, RECOMMENDATION_VERSION

SHEET = EVAL_DIR / "sentiment_labels.json"
BOOKLET = EVAL_DIR / "sentiment_booklet.md"
REPORT = EVAL_DIR / "sentiment_check.md"
RUNS = EVAL_DIR / "results" / "sentiment"  # one folder per analysis run (kept in git)
SOURCES_PER_REPORT = 2
SOURCE_SEED = 11
KINDS = ("section", "overall", "source")

# The agent's own label words (app/agents/analysis/prompts.py), so people and the agent label the same thing.
LABEL_DEFINITIONS = {
    "positive": "mostly favourable developments",
    "negative": "mostly problems, risks, decline",
    "neutral": "facts without a clear direction",
    "mixed": "clearly both favourable and unfavourable",
    "insufficient": "too little text to judge",
}
ITEM_WHAT = {
    "section": "the section's text only",
    "overall": "the whole report",
    "source": "only the report sentences that cite this source (how the report uses it)",
}


class RecVerdict(BaseModel):
    model_config = ConfigDict(extra="ignore")

    verdict: Literal["yes", "partial", "no"]
    reason: str = ""


# ---- the labelling sheet ----


def _views(topic_id: str):
    from app.agents.analysis.input import load_report, section_views, sentences_citing

    report = load_report(frozen_report(topic_id))
    return report, section_views(report), sentences_citing(report)


def sheet_items(topic_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """Every item to label, in reading order: per report its sections, the report as a whole, and sampled sources."""
    items = []
    for topic in load_topics():
        if topic_ids and topic.id not in topic_ids or not frozen_report(topic.id):
            continue
        report, views, citing = _views(topic.id)
        for view in views:
            if not view.is_empty:
                items.append({"id": f"{topic.id}/{view.section_id}", "topic_id": topic.id, "kind": "section",
                              "section_id": view.section_id, "title": view.title})
        items.append({"id": f"{topic.id}/overall", "topic_id": topic.id, "kind": "overall", "title": report.title})
        cited = sorted(citing)
        rng = random.Random(f"{SOURCE_SEED}-{topic.id}")
        for source_id in sorted(rng.sample(cited, min(SOURCES_PER_REPORT, len(cited)))):
            items.append({"id": f"{topic.id}/source/{source_id}", "topic_id": topic.id, "kind": "source",
                          "source_id": source_id, "title": _source_title(report, source_id)})
    for item in items:
        item.update({"a": None, "b": None, "settled": None, "note": ""})
    return items


def _source_title(report, source_id: int) -> str:
    for source in report.sources:
        if int(source.id) == source_id:
            return source.title or source.url
    return f"source {source_id}"


def load_sheet(path: Path = SHEET) -> dict[str, Any]:
    if not path.exists():
        return {"labels": list(LABELS), "definitions": LABEL_DEFINITIONS, "items": [], "recommendation_checks": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    for item in data.get("items", []):
        for who in ("a", "b", "settled"):
            if item.get(who) not in (None, *LABELS):
                raise ValueError(f"{path.name}: {item['id']} has an unknown {who} label {item.get(who)!r}")
    return data


def write_sheet(path: Path = SHEET, topic_ids: list[str] | None = None) -> dict[str, int]:
    """Create or update the sheet. Labels already given are always kept; new items are added, items no longer in the
    test set are dropped only when they carry no label."""
    old = load_sheet(path)
    given = {item["id"]: item for item in old.get("items", [])}
    items = []
    for item in sheet_items(topic_ids):
        previous = given.pop(item["id"], None)
        if previous:
            item.update({k: previous.get(k) for k in ("a", "b", "settled", "note")})
        items.append(item)
    kept_old = [item for item in given.values() if any(item.get(k) for k in ("a", "b", "settled"))]
    data = {
        "how_to": "Two people label every item on their own: put your label in 'a' (first person) or 'b' (second "
        "person), one of the labels below, reading the item in eval/sentiment_booklet.md. Do not look at the other "
        "person's labels or at the agent's output first. Afterwards, where a and b differ, agree on one label and "
        "put it in 'settled'. 'note' is free text.",
        "labels": list(LABELS),
        "definitions": LABEL_DEFINITIONS,
        "items": items + kept_old,
        "recommendation_checks": old.get("recommendation_checks", []),
    }
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"items": len(items), "kept_without_report": len(kept_old)}


def booklet(topic_ids: list[str] | None = None) -> str:
    """The texts the people read, item by item, with the same ids as the sheet."""
    lines = ["# Sentiment labelling booklet (E11)", "",
             "Label each item with ONE of these labels (the analysis agent's own definitions):", ""]
    lines += [f"- **{label}**: {meaning}" for label, meaning in LABEL_DEFINITIONS.items()]
    lines += ["", "Judge the tone of what the report says, not whether you agree with it. What to read for each kind:",
              ""]
    lines += [f"- **{kind}**: {what}" for kind, what in ITEM_WHAT.items()]
    lines += ["", "Write your labels in `eval/sentiment_labels.json` (your column: a or b). Do not look at the agent's "
              "labels first.", ""]
    wanted = {item["id"] for item in sheet_items(topic_ids)}
    for topic in load_topics():
        if topic_ids and topic.id not in topic_ids or not frozen_report(topic.id):
            continue
        report, views, citing = _views(topic.id)
        lines += [f"## {topic.id}: {report.title}", ""]
        for view in views:
            if f"{topic.id}/{view.section_id}" in wanted:
                lines += [f"### `{topic.id}/{view.section_id}` section: {view.title}", "", view.text_plain, ""]
        lines += [f"### `{topic.id}/overall` the whole report", "",
                  "Label the report as a whole, from the sections above.", ""]
        for source_id in sorted(citing):
            if f"{topic.id}/source/{source_id}" in wanted:
                lines += [f"### `{topic.id}/source/{source_id}` source {source_id}: {_source_title(report, source_id)}",
                          ""]
                lines += [f"- ({section_id}) {sentence}" for section_id, sentence in citing[source_id]]
                lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def gold_labels(items: list[dict[str, Any]]) -> tuple[dict[str, str], dict[str, int]]:
    """Gold label per item id, and counts of the items that are not gold yet."""
    gold, pending = {}, {"unlabelled": 0, "one_label": 0, "unsettled": 0}
    for item in items:
        a, b, settled = item.get("a"), item.get("b"), item.get("settled")
        if settled:
            gold[item["id"]] = settled
        elif a and b and a == b:
            gold[item["id"]] = a
        elif a and b:
            pending["unsettled"] += 1
        elif a or b:
            pending["one_label"] += 1
        else:
            pending["unlabelled"] += 1
    return gold, pending


# ---- analysis runs ----


class RunStopped(RuntimeError):
    """The AI became unavailable (free-tier limits); the topic was not saved. Run again later."""


def run_analysis_on_topics(name: str, topic_ids: list[str] | None = None, *, llm=None, max_calls: int | None = None,
                           runs_dir: Path = RUNS, log: Callable[[str], None] = print) -> dict[str, int]:
    """Analyse every frozen report not yet saved in this run. Raises RunStopped when the AI is unavailable."""
    from app.agents.analysis.context import AnalysisContext
    from app.agents.analysis.graph import run_analysis

    folder = runs_dir / name
    folder.mkdir(parents=True, exist_ok=True)
    done = skipped = calls = 0
    for topic in load_topics():
        if topic_ids and topic.id not in topic_ids:
            continue
        path = folder / f"{topic.id}.json"
        report = frozen_report(topic.id)
        if path.exists() or not report:
            skipped += 1
            continue
        left = None if max_calls is None else max_calls - calls
        if left is not None and left <= 0:
            log(f"Stopped: the cap of {max_calls} AI calls is reached; run again to continue.")
            break
        ctx = AnalysisContext(llm=llm, max_requests=left)
        analysis = run_analysis(report, ctx=ctx)
        calls += ctx.requests
        if ctx.unavailable:
            raise RunStopped(f"{topic.id}: the AI is unavailable (rate limited or down); nothing saved for it")
        if ctx.capped:
            log(f"Stopped: the cap of {max_calls} AI calls was reached during {topic.id}; it was not saved.")
            break
        path.write_text(json.dumps({"topic_id": topic.id, "calls": ctx.requests,
                                    "analysis": analysis.model_dump(mode="json")}, indent=1) + "\n", encoding="utf-8")
        log(f"{topic.id}: overall {analysis.overall.label}, {len(analysis.sections)} sections, {ctx.requests} calls")
        done += 1
    return {"done": done, "skipped": skipped, "calls": calls}


def load_run(name: str, runs_dir: Path = RUNS) -> dict[str, dict[str, Any]]:
    folder = runs_dir / name
    if not folder.exists():
        return {}
    return {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("t*.json"))}


def predicted_labels(run: dict[str, dict[str, Any]]) -> dict[str, str]:
    """Item id -> the agent's label, for every section, overall and source of a run."""
    labels = {}
    for topic_id, saved in run.items():
        analysis = saved["analysis"]
        for section in analysis.get("sections", []):
            labels[f"{topic_id}/{section['section_id']}"] = section["label"]
        labels[f"{topic_id}/overall"] = analysis["overall"]["label"]
        for source in analysis.get("sources", []):
            labels[f"{topic_id}/source/{source['source_id']}"] = source["label"]
    return labels


# ---- recommendation support ----


def judge_recommendations(name: str, judge, runs_dir: Path = RUNS, log: Callable[[str], None] = print) -> dict:
    """Ask the judge whether every recommendation of a run is supported by the sections it names. Saved to
    <run>/recommendations.json. The judge's cache makes a repeat free; JudgeStop (limits) propagates."""
    from eval.judge import JudgeStop

    run = load_run(name, runs_dir)
    out_path = runs_dir / name / "recommendations.json"
    results = json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else {}
    try:
        for topic_id, saved in run.items():
            texts = {s["section_id"]: s for s in frozen_report(topic_id)["sections"]}
            for i, rec in enumerate(saved["analysis"].get("recommendations", []), 1):
                rec_id = f"{topic_id}/rec/{i}"
                if rec_id in results:
                    continue
                sections = "\n".join(
                    f'Section "{texts[sid]["title"]}" ({sid}): <<<{texts[sid]["text"]}>>>'
                    for sid in rec["section_ids"] if sid in texts
                )
                prompt = RECOMMENDATION_PROMPT.format(kind=rec["kind"], text=rec["text"], sections=sections)
                answer = judge.ask("recommendation", RECOMMENDATION_VERSION, prompt, RecVerdict)
                if answer.value is None:
                    continue
                results[rec_id] = {"topic_id": topic_id, "kind": rec["kind"], "text": rec["text"],
                                   "section_ids": rec["section_ids"], "verdict": answer.value.verdict,
                                   "reason": answer.value.reason, "model": answer.model}
    except JudgeStop as stop:
        log(f"Stopped: {stop}")
        raise
    finally:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(results, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return results


def pick_recommendation_checks(name: str, size: int = 20, seed: int = 7, path: Path = SHEET,
                               runs_dir: Path = RUNS) -> int:
    """Copy a seeded sample of judged recommendations into the sheet for a person to check (kept if present)."""
    judged_path = runs_dir / name / "recommendations.json"
    judged = json.loads(judged_path.read_text(encoding="utf-8")) if judged_path.exists() else {}
    data = load_sheet(path)
    checks = data.setdefault("recommendation_checks", [])
    have = {c["id"] for c in checks}
    pool = sorted(k for k in judged if k not in have)
    for rec_id in random.Random(seed).sample(pool, max(0, min(size - len(checks), len(pool)))):
        j = judged[rec_id]
        checks.append({"id": rec_id, "kind": j["kind"], "text": j["text"], "section_ids": j["section_ids"],
                       "judge": j["verdict"], "judge_reason": j["reason"], "person": None, "person_reason": ""})
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return len(checks)


# ---- the report ----


def scores(sheet: dict[str, Any], run_names: list[str], runs_dir: Path = RUNS) -> dict[str, Any]:
    """Everything the report shows, as data (also what the tests check)."""
    items = sheet.get("items", [])
    kind_of = {item["id"]: item["kind"] for item in items}
    gold, pending = gold_labels(items)
    out: dict[str, Any] = {"items": len(items), "gold": len(gold), "pending": pending, "agreement": {},
                           "accuracy": {}, "stability": {}, "recommendations": {}}
    for kind in KINDS:
        both = [i for i in items if i["kind"] == kind and i.get("a") and i.get("b")]
        out["agreement"][kind] = {"n": len(both), "kappa": cohen_kappa([i["a"] for i in both], [i["b"] for i in both]),
                                  "same": sum(i["a"] == i["b"] for i in both)}
    runs = {name: predicted_labels(load_run(name, runs_dir)) for name in run_names}
    if run_names:
        predicted = runs[run_names[0]]
        for kind in KINDS:
            ids = sorted(k for k in gold if kind_of.get(k) == kind and k in predicted)
            out["accuracy"][kind] = label_scores([gold[k] for k in ids], [predicted[k] for k in ids])
    if len(run_names) >= 2:
        first, second = runs[run_names[0]], runs[run_names[1]]
        for kind in KINDS:
            ids = {k for k in set(first) & set(second) if _kind(k) == kind}
            out["stability"][kind] = changed_share({k: first[k] for k in ids}, {k: second[k] for k in ids})
    if run_names:
        judged_path = runs_dir / run_names[0] / "recommendations.json"
        judged = json.loads(judged_path.read_text(encoding="utf-8")) if judged_path.exists() else {}
        verdicts = [j["verdict"] for j in judged.values()]
        checks = [c for c in sheet.get("recommendation_checks", []) if c.get("person")]
        out["recommendations"] = {
            "judged": len(verdicts),
            "yes": verdicts.count("yes"), "partial": verdicts.count("partial"), "no": verdicts.count("no"),
            "supported_share": round(verdicts.count("yes") / len(verdicts), 4) if verdicts else None,
            "person_checked": len(checks),
            "person_agrees": sum(c["person"] == c["judge"] for c in checks),
        }
    return out


def _kind(item_id: str) -> str:
    return "overall" if item_id.endswith("/overall") else "source" if "/source/" in item_id else "section"


def _pct(value: float | None) -> str:
    return "not measured" if value is None else f"{value * 100:.1f}%"


def markdown(result: dict[str, Any], run_names: list[str]) -> str:
    lines = ["# Sentiment and recommendation check (E11)", "",
             "Written by `scripts/sentiment_check.py report` from `eval/sentiment_labels.json` and the analysis runs "
             f"in `eval/results/sentiment/` ({', '.join(run_names) or 'none yet'}). Method: `eval/sentiment_eval.py`.",
             "", "## 1. The gold labels", "",
             f"{result['items']} items to label; {result['gold']} have a gold label (both people agree, or settled). "
             f"Not gold yet: {result['pending']['unlabelled']} unlabelled, {result['pending']['one_label']} with one "
             f"person's label, {result['pending']['unsettled']} disagreements to settle.", "",
             "| Item kind | Labelled by both | Same label | Cohen's kappa |", "| --- | --- | --- | --- |"]
    for kind in KINDS:
        a = result["agreement"][kind]
        kappa = "not measured" if a["kappa"] is None else f"{a['kappa']:.2f}"
        lines.append(f"| {kind} | {a['n']} | {a['same']} | {kappa} |")
    lines += ["", "Kappa: 1 = full agreement, 0 = what chance would give. Above 0.6 is usually called substantial.",
              "", "## 2. The agent against the gold labels", ""]
    if not result["accuracy"] or not any(s["n"] for s in result["accuracy"].values()):
        lines.append("*Waiting for gold labels and an analysis run.*")
    else:
        lines += ["| Item kind | Items | Accuracy | Macro-F1 | Always-the-most-common-label baseline |",
                  "| --- | --- | --- | --- | --- |"]
        for kind, s in result["accuracy"].items():
            lines.append(f"| {kind} | {s['n']} | {_pct(s['accuracy'])} | {_pct(s['macro_f1'])} | "
                         f"{_pct(s['majority_baseline'])} |")
        for kind, s in result["accuracy"].items():
            if not s["n"]:
                continue
            used = list(s["confusion"])
            lines += ["", f"Confusion table, {kind} (rows: gold label, columns: the agent's label):", "",
                      "| gold \\ agent | " + " | ".join(used) + " |", "| --- |" + " --- |" * len(used)]
            lines += [f"| {g} | " + " | ".join(str(s["confusion"][g][p]) for p in used) + " |" for g in used]
    lines += ["", "## 3. Stability (the same reports analysed twice)", ""]
    if not result["stability"]:
        lines.append("*Waiting for a second analysis run.*")
    else:
        lines += ["| Item kind | Items in both runs | Label changed | Share changed |", "| --- | --- | --- | --- |"]
        for kind, s in result["stability"].items():
            lines.append(f"| {kind} | {s['n']} | {s['changed']} | {_pct(s['share'])} |")
    lines += ["", "## 4. Recommendations: supported by the sections they name?", ""]
    r = result["recommendations"]
    if not r or not r["judged"]:
        lines.append("*Waiting for `judge-recs`.*")
    else:
        lines += [f"The judge checked {r['judged']} recommendations: {r['yes']} supported, {r['partial']} partly, "
                  f"{r['no']} not ({_pct(r['supported_share'])} fully supported).",
                  f"A person checked {r['person_checked']} of the judge's decisions and agreed with "
                  f"{r['person_agrees']}."]
    return "\n".join(lines) + "\n"
