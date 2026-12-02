# Sentiment and recommendation check (E11)

Written by `scripts/sentiment_check.py report` from `eval/sentiment_labels.json` and the analysis runs in `eval/results/sentiment/` (none yet). Method: `eval/sentiment_eval.py`.

## 1. The gold labels

237 items to label; 0 have a gold label (both people agree, or settled). Not gold yet: 237 unlabelled, 0 with one person's label, 0 disagreements to settle.

| Item kind | Labelled by both | Same label | Cohen's kappa |
| --- | --- | --- | --- |
| section | 0 | 0 | not measured |
| overall | 0 | 0 | not measured |
| source | 0 | 0 | not measured |

Kappa: 1 = full agreement, 0 = what chance would give. Above 0.6 is usually called substantial.

## 2. The agent against the gold labels

*Waiting for gold labels and an analysis run.*

## 3. Stability (the same reports analysed twice)

*Waiting for a second analysis run.*

## 4. Recommendations: supported by the sections they name?

*Waiting for `judge-recs`.*
