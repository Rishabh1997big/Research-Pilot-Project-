# Analysis output format (Module 2)

The analysis agent reads a finished report and writes one **analysis JSON** about it: sentiment per section, per
source and overall, plus recommendations. This page describes that JSON. The web app is built against it.

- Models: `app/agents/analysis/schema.py` (task D1 / A0). Format version: `ANALYSIS_SCHEMA_VERSION = 1`.
- The analysis runs only when someone asks for it, never inside report writing or a chat answer (D7 / A6).
- **Nothing is invented.** Every section id (`"s3"`) and source id (`3`) in an analysis exists in the report it
  analyses. A recommendation without a section link is dropped, not shown.
- **Checked by the models:** source ids run from 1 up and no list repeats an id; `insufficient` has confidence 0;
  `positive`, `negative` and `mixed` name at least one evidence source; `overall` has the section id `"overall"`, and
  no section may use that id.

## How it runs (D3 to D9)

| Step | Code | AI calls |
| --- | --- | --- |
| Read the report into plain sections | `app/agents/analysis/input.py` | 0 |
| Sentiment per section (short sections up to 6 per call, groups in parallel) | `sentiment.py` | 1 per long section or group |
| Sentiment per source (all sources at once) | `sentiment.py` | 1 |
| Overall sentiment (label decided in code, the AI writes the reason) | `sentiment.py` | 1 |
| Recommendations (checked item by item in code) | `recommendations.py` | 1 |
| The flow (its own LangGraph graph), saving, staleness | `graph.py`, `store.py` | |

- A step that fails adds a warning and marks its results "insufficient"; the analysis still finishes.
- A section longer than 6,000 characters is cut (at a sentence end) before any AI call, with a warning.
- `uv run python scripts/analysis_smoke.py --report <id>` (or `--file <report.json>`) runs the real analysis with a cap of
  15 AI calls and prints the time, the calls and a summary. Target: under 60 seconds, at most 15 calls.

### API (owner-only when `ACCOUNTS_REQUIRED=true`)

- `POST /api/analysis/{report_id}`: starts the analysis in the background, `202 {"status": "running"}`;
  `409 E_ANALYSIS_RUNNING` when one is already running.
- `GET /api/analysis/{report_id}`: `{"status": "running" | "done" | "failed", "analysis": {...} | null, "stale": bool,
  "message": "..."}`. `404 E_REPORT_NOT_FOUND` for an unknown report, `404 E_ANALYSIS_NOT_FOUND` when there is none yet.
- Saved as one JSON file per report under `data/analysis/` (`ANALYSIS_DIR`).
- Deleting a report (by itself or with its account) deletes its analysis too.
- A run in which the AI never answered (an outage, a missing key) saves nothing and ends "failed": an earlier good
  analysis is kept. A run where only some steps failed is saved, with warnings.
- The report downloads (PDF, Word, Markdown) add an "Analysis" part when a fresh (not stale) analysis exists.
- The web app shows it under each report ("Analysis", above the sources).

## Labels

| Label | Meaning |
| --- | --- |
| `positive` | mostly favourable developments |
| `negative` | mostly problems, risks or decline |
| `neutral` | facts without a clear direction |
| `mixed` | clearly both favourable and unfavourable |
| `insufficient` | not enough text to judge (an empty section, a very short one, or a failed step); confidence is 0 |

## Fields

### `Analysis` (the whole file)

| Field | Type | Meaning |
| --- | --- | --- |
| `report_id` | string | The report analysed (the same as its research `run_id`). |
| `report_version` | integer or null | The report's `version` at analysis time; null when the report has none. |
| `report_hash` | string | sha256 of the report's sections (`section_id` + `text`, in order). When it no longer matches the current report, the analysis is **stale** and the UI offers "re-run analysis" (D7 / A6 fixes the exact rule). |
| `overall` | SectionSentiment | The sentiment of the whole report; its `section_id` is always `"overall"`. |
| `sections` | list of SectionSentiment | One entry per report section, in report order. |
| `sources` | list of SourceSentiment | One entry per analysed source. Broken sources are not in the report, so not here. |
| `recommendations` | list of Recommendation | Takeaways, opportunities, risks and next steps. |
| `warnings` | list of strings | Plain-English notes on steps that failed or were skipped. The analysis is still usable. |
| `model` | string | The AI model that really answered, as `"provider/model"` (the backup provider's model when the backup answered). |
| `created_at` | string | When the analysis was made (ISO 8601, UTC). |

### `SectionSentiment`

| Field | Type | Meaning |
| --- | --- | --- |
| `section_id` | string | The report section (`"s1"` ...), or `"overall"`. |
| `label` | Label | See the table above. |
| `confidence` | number 0 to 1 | How sure the judge is; 0 for `insufficient`. |
| `justification` | string, at most 240 characters | Why this label, in plain English. |
| `evidence_source_ids` | list of integers | Report sources behind the judgement, only ids cited in that section. At least one for `positive`, `negative` and `mixed`; may be empty for `neutral` and `insufficient`. |

### `SourceSentiment`

| Field | Type | Meaning |
| --- | --- | --- |
| `source_id` | integer | The report source (`[n]` in the text). |
| `label` | Label | The tone of the sentences that cite this source. |
| `justification` | string, at most 240 characters | Why this label. |
| `section_ids` | list of strings | The sections where the source is cited. |

### `Recommendation`

| Field | Type | Meaning |
| --- | --- | --- |
| `kind` | `takeaway`, `opportunity`, `risk` or `next_step` | What sort of item it is. |
| `text` | string, at most 300 characters | The recommendation itself. |
| `section_ids` | list of strings, never empty | The sections it is based on. |
| `source_ids` | list of integers | The sources behind it. Empty only for a `next_step`. |

## Example

A full example for `eval/fixtures/reports/synthetic-ev-2w.json` (electric two-wheelers in Examplestan). The labels
and texts are made up by hand for the web app; the section ids and source ids are the report's real ones, and every
`evidence_source_ids` entry is cited in its section. `tests/analysis/test_schema.py` checks that this example parses
and that its ids exist in the report.

```json
{
  "report_id": "synthetic-ev-2w",
  "report_version": 1,
  "report_hash": "f60a566215b23b05f8b55e1bd38f4b502b77705af3241711db037e889c64f560",
  "overall": {
    "section_id": "overall",
    "label": "positive",
    "confidence": 0.7,
    "justification": "Most sections describe strong growth, new factories and supportive policy; the risks in the outlook are real but smaller.",
    "evidence_source_ids": [1, 2, 3, 4, 5]
  },
  "sections": [
    {
      "section_id": "s1",
      "label": "positive",
      "confidence": 0.85,
      "justification": "Sales grew about 44 percent in one year, although electric models are still far from the 2030 target.",
      "evidence_source_ids": [1, 2]
    },
    {
      "section_id": "s2",
      "label": "positive",
      "confidence": 0.6,
      "justification": "Leading makers hold large shares and one opened a second factory, a sign of growth.",
      "evidence_source_ids": [1, 4]
    },
    {
      "section_id": "s3",
      "label": "positive",
      "confidence": 0.7,
      "justification": "A purchase subsidy and a much lower goods tax favour electric two-wheelers.",
      "evidence_source_ids": [2, 3]
    },
    {
      "section_id": "s4",
      "label": "neutral",
      "confidence": 0.55,
      "justification": "Counts of charging points, battery prices and swapping stations, given without a clear judgement.",
      "evidence_source_ids": [4, 5]
    },
    {
      "section_id": "s5",
      "label": "mixed",
      "confidence": 0.75,
      "justification": "Strong sales are expected in 2026, but battery supply and the end of the subsidy are named as risks.",
      "evidence_source_ids": [2, 3, 5]
    }
  ],
  "sources": [
    {
      "source_id": 1,
      "label": "positive",
      "justification": "Cited for record sales, fast growth and market shares.",
      "section_ids": ["s1", "s2"]
    },
    {
      "source_id": 2,
      "label": "positive",
      "justification": "Cited for the electric share of sales, the tax advantage and the 2026 forecast.",
      "section_ids": ["s1", "s3", "s5"]
    },
    {
      "source_id": 3,
      "label": "mixed",
      "justification": "Cited for the subsidy and the 2030 target, and also for the subsidy ending in 2027.",
      "section_ids": ["s1", "s3", "s5"]
    },
    {
      "source_id": 4,
      "label": "positive",
      "justification": "Cited for a new factory and the growth of battery swapping stations.",
      "section_ids": ["s2", "s4"]
    },
    {
      "source_id": 5,
      "label": "neutral",
      "justification": "Cited for charging and battery figures, and for battery supply as a risk.",
      "section_ids": ["s4", "s5"]
    }
  ],
  "recommendations": [
    {
      "kind": "takeaway",
      "text": "Electric two-wheeler sales in Examplestan grew about 44 percent in 2025, but they are still only 6.1 percent of all two-wheeler sales.",
      "section_ids": ["s1"],
      "source_ids": [1, 2]
    },
    {
      "kind": "opportunity",
      "text": "Models with a removable battery qualify for the Clean Ride subsidy until 31 March 2027.",
      "section_ids": ["s3"],
      "source_ids": [3]
    },
    {
      "kind": "risk",
      "text": "Demand may fall when the subsidy ends in 2027, and battery supply is named as a main risk.",
      "section_ids": ["s5"],
      "source_ids": [3, 5]
    },
    {
      "kind": "next_step",
      "text": "Follow the decision on extending the subsidy beyond March 2027.",
      "section_ids": ["s3", "s5"],
      "source_ids": []
    }
  ],
  "warnings": [],
  "model": "groq/openai/gpt-oss-20b",
  "created_at": "2026-11-30T10:00:00+00:00"
}
```
