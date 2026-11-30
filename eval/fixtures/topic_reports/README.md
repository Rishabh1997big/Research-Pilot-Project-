# Frozen topic reports (freeze 1)

One research report per topic in `eval/topics.json` (`t01.json` to `t30.json`). The chatbot questions in
`eval/qa_set.json` are answered from these files: every `expected_answer` comes from its topic's report here, and every
`expected_sections` id is a section of that report (checked by `load_qa_set` and `tests/test_eval_datasets.py`).

## These files never change

Chatbot scores are only comparable while the reports stay the same. Do not edit, regenerate or "fix" a file here, even
one with a known defect (see below). A new freeze goes into a new folder (for example `topic_reports_2/`), together
with a new set of expected answers written from it.

## How they were made

| | |
| --- | --- |
| Date | 30 November 2026, 09:18 to 10:17 UTC |
| Script | `uv run python scripts/freeze_topic_reports.py --max-calls 1500 --rpm 20` |
| Settings | version 2: `verify_enabled=true`, `version_tag=v2`; outline approved without changes; no change requests |
| Model | `gemini/gemini-3.1-flash-lite` for every role, with `groq/openai/gpt-oss-120b` as the automatic fallback. Gemini failed 14 times (ReadTimeout, 504) and those calls went to Groq, so some reports were partly written by the fallback model. The run does not record which calls did. |
| Search | Tavily |
| Cost | 518 AI calls in total (about 17 per topic); 76 to 229 seconds per topic |
| Pages | the searches and pages read are in `eval/cache/research/` (not in git, about 118 MB), so a later run with `cache_mode=readonly` and that `cache_dir` reads exactly the same material |
| Failed topics | none: 30 of 30 saved on the first attempt |

`_manifest.json` records every attempt: status, run id, report id, seconds and the run's metrics (AI calls, tokens,
searches, fetches, latency).

## Known defects in these reports

These are research-agent bugs found while writing the expected answers. They are left in place on purpose (the files
never change) and reported to the research agent's owner. No expected answer depends on a defective sentence, except
q70, which quotes the one species named before the cut-off in t24.

| Report | Section | Defect |
| --- | --- | --- |
| t29 | s2 | internal passage ids in the text, e.g. `(source_ids: ["P23"])`, before each valid `[n]` citation |
| t30 | s4 | every sentence also carries internal passage ids (`source_ids: ["P43"]` and so on, 13 of them), next to its valid `[n]` citation |
| t11 | s5 | sources cited as text ("according to S10", 6 times) instead of `[n]` |
| t10 | s2, s5 | stray `[` before valid markers, 7 in each section |
| t28 | s4, s5 | the same "$400 million a year from fees on American exports" passage in both sections; both cut off ("impact the profits of U.S.") |
| t24 | s3 | ends mid-sentence ("commercial cultivation of G. edulis, G.") |
| t06 | s2 | a list cut off with "..." ("Quorn Foods...") |
| t12 | s5 | opens with an off-topic sentence about the Nigeria millet market |
| t15 | s3 | an off-topic paragraph about Yemen's water ministry |
| t21 | s1, s5 | conflicting 2026 global growth figures (2.9% and 3.3%) |

## Coverage gaps found

Some answerable questions could not be answered from their report and were rewritten to something the report does
say, keeping the same aspect (never turned into a refusal). For these eight the report has nothing on the aspect at
all, so the rewritten question only touches it: q07 (t03 leading UPI apps), q20 (t07 kirana stores), q28 (t10 data
centres), q35 (t12 Indian government measures), q43 (t15 Bengaluru 2024), q65 (t22 EU taxonomy), q70 (t24 species and
uses), q83 (t28 India). The coverage metric (E3 to E5) should find the same gaps.
