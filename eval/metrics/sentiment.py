"""E11: how well the analysis agent's sentiment labels agree with careful people (pure functions, no AI).

    kappa = cohen_kappa(labeller_a, labeller_b)          # agreement of two people, chance removed
    scores = label_scores(gold, predicted)               # accuracy, macro-F1, confusion table, majority baseline
    changed = changed_share(run1, run2)                  # stability: share of labels that changed between two runs

Labels are the analysis agent's five (app/agents/analysis/schema.py). Macro-F1 averages the F1 score of every label
that occurs in the gold labels or the predictions, so a rare label ("negative") counts as much as a common one. The
majority baseline is the accuracy of always answering the most common gold label: a model must beat it to be useful.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

LABELS = ("positive", "neutral", "negative", "mixed", "insufficient")


def cohen_kappa(a: Sequence[str], b: Sequence[str]) -> float | None:
    """Cohen's kappa of two labellings of the same items: 1 = full agreement, 0 = what chance gives, below 0 = worse
    than chance. None when there are no items. When both labellers use one and the same label for every item (no
    variation, chance agreement 1), kappa is 1.0 if they agree everywhere."""
    if len(a) != len(b):
        raise ValueError("both labellings must cover the same items")
    n = len(a)
    if not n:
        return None
    observed = sum(x == y for x, y in zip(a, b, strict=True)) / n
    count_a, count_b = Counter(a), Counter(b)
    expected = sum(count_a[label] * count_b[label] for label in set(a) | set(b)) / (n * n)
    if expected == 1:
        return 1.0 if observed == 1 else 0.0
    return round((observed - expected) / (1 - expected), 4)


def confusion(gold: Sequence[str], predicted: Sequence[str]) -> dict[str, dict[str, int]]:
    """Rows: the gold label; columns: the predicted label; only labels that occur."""
    used = [label for label in LABELS if label in set(gold) | set(predicted)]
    table = {g: dict.fromkeys(used, 0) for g in used}
    for g, p in zip(gold, predicted, strict=True):
        table[g][p] += 1
    return table


def label_scores(gold: Sequence[str], predicted: Sequence[str]) -> dict:
    """Accuracy, macro-F1, per-label precision/recall/F1, the confusion table and the majority baseline."""
    if len(gold) != len(predicted):
        raise ValueError("gold and predicted labels must cover the same items")
    n = len(gold)
    if not n:
        return {"n": 0, "accuracy": None, "macro_f1": None, "majority_baseline": None, "per_label": {}, "confusion": {}}
    per_label = {}
    for label in [x for x in LABELS if x in set(gold) | set(predicted)]:
        tp = sum(g == p == label for g, p in zip(gold, predicted, strict=True))
        fp = sum(p == label != g for g, p in zip(gold, predicted, strict=True))
        fn = sum(g == label != p for g, p in zip(gold, predicted, strict=True))
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        per_label[label] = {"gold": tp + fn, "precision": round(precision, 4), "recall": round(recall, 4),
                            "f1": round(f1, 4)}
    majority = Counter(gold).most_common(1)[0][1] / n
    return {
        "n": n,
        "accuracy": round(sum(g == p for g, p in zip(gold, predicted, strict=True)) / n, 4),
        "macro_f1": round(sum(s["f1"] for s in per_label.values()) / len(per_label), 4),
        "majority_baseline": round(majority, 4),
        "per_label": per_label,
        "confusion": confusion(gold, predicted),
    }


def changed_share(first: dict[str, str], second: dict[str, str]) -> dict:
    """Stability: of the items labelled in both runs, how many got a different label the second time."""
    both = sorted(set(first) & set(second))
    changed = [key for key in both if first[key] != second[key]]
    return {"n": len(both), "changed": len(changed), "share": round(len(changed) / len(both), 4) if both else None,
            "items": changed}
