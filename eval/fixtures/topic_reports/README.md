# Frozen topic reports (E2)

One report per test topic in `eval/topics.json`, frozen on 30 Nov 2026. The chatbot questions in `eval/qa_set.json`
were answered from these files, so **they never change**: a new freeze is a new folder.

- Each file is `{"topic_id", "topic", "source", "made_at", "metrics", "report"}`; `report` is the frozen report format.
- 8 topics reuse a real report made on 27-29 Nov 2026 by the research agent on exactly that topic (`source` names the
  saved report): t02, t07, t17, t19, t23, t24, t27, t29. Their pages are not in the evaluation's page cache, so the
  v1/v2 runs (E7, E9) use the other topics.
- The other 22 were made by `scripts/freeze_topic_reports.py` with version 2 settings (the self-check on), the outline
  approved as proposed, no delivery to the chatbot, and the pages and searches saved in `eval/cache/research/` so later
  evaluation runs read the same web. Models: the team AI layer (Groq `openai/gpt-oss-120b`, Gemini as spare). About 17
  AI calls and 1 to 4 minutes per report.
- Failed topics, if any, are listed in `freeze_log.json`.

## What reading them showed (research agent issues)

The evaluation only reads the app. These were found while writing the expected answers. Issue 1 (and 2, which came from
the same cause) is fixed in the research agent since 1 Dec 2026 (`strip_working_notes` in `app/agents/research/text.py`):
new reports and rewritten sections are clean. **These frozen reports keep the notes on purpose**: a frozen test set never
changes.

1. **Internal ids leak into report text.** Several reports contain the writer's working labels in the sentences, for
   example `(source_ids: ["P25","P26"])` (t01, t06, t09, t10, t11, t14, t28), `【P8】` (t10), `"is_claim": true` (t06, t10)
   and "according to S15" (t11). They are harmless for the `[n]` contract check but read badly and confuse the judge.
2. **Stray brackets** such as `[ [3]` in t03's last section.
3. **Failed sections** stay in some reports (for example t02 section 1, t29 section 4 on side effects), so a few
   questions had to be rewritten to what the report does cover.
