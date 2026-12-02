# Evaluation report (Module 4)

Status, 30 Nov 2026: **the method is complete and tested; the version 1 against version 2 numbers are not in yet.**
The comparison runs (E9) need about 800 AI calls on the free tiers, so they take two days with fresh quotas. The
commands are in `eval/runs_log.md`; when they finish, sections 3 and 4 below are filled from the run files with
`scripts/compare_runs.py` and `scripts/make_eval_charts.py`. Every number in this report must come from a committed
run file in `eval/results/runs/`.

## 1. What is tested

| Part | What | Where |
| --- | --- | --- |
| Topics | 30 test topics of 27 kinds (market, policy, science, history, recent news, contested, niche, ...), each with 5 or 6 aspects a good report must cover | `eval/topics.json`, `eval/topic_kinds.json` |
| Frozen reports | One real report per topic, frozen on 30 Nov 2026 (22 new, 8 reused) | `eval/fixtures/topic_reports/` |
| Chat questions | 90: two answerable and one to refuse per topic; every answer written from the frozen report, with the sections it uses (15 questions rewritten where the report did not cover them) | `eval/qa_set.json` |
| Versions | v1: the research agent without its self-check; v2: with it. Same models, temperature 0, and the same saved web pages (read only) | `eval/config.py` |
| Comparison topics | 10 of the 22 new topics, one per kind where possible, chosen before any run | `eval/runs_log.md` |
| Models | The team AI layer: Gemini 3.1 Flash-Lite, Groq gpt-oss-120b as the spare; the same layer is the judge | run files, `models` |

## 2. How each metric works

**Report quality**

- **Citation validity.** Every (sentence, source) pair is checked twice: the link must answer (the app's own link
  checker) and the AI judge must say the cited page supports the sentence ("yes"; "partial" does not count). Score =
  pairs that pass both / all pairs; a second score leaves out pairs that could not be checked (a site refusing robots,
  a page with no saved text). The judge sees each cited page once, with every sentence citing it; for a long page it
  sees the parts that match those sentences (prompt `citation-v2`).
- **Hallucination rate.** A claim is a sentence with at least one citation. It is unsupported when none of its cited
  pages supports it. Rate = unsupported claims / judged claims. Built from the same judge answers, no extra AI calls.
- **Coverage.** The judge checks each expected aspect of the topic against the report; score = covered / all.
- **Structure and readability.** The judge grades order, clarity, no repetition and focus from 1 to 5 with a fixed
  rubric (`structure-v1`); next to it, free counts of repeated and cut-off sentences.
- **Source diversity** (free counts): sources, domains, the largest share of one domain.

**Chat quality**

- **Refusal recall / wrong refusals.** Questions that must be refused and are, and answerable ones refused by mistake.
- **Retrieval hit rate.** The share of answerable questions where an excerpt came from the expected section.
- **Faithfulness, answer relevancy, context precision, context recall** (the RAGAS definitions), from one cached
  judge call per answered question (`chat-quality-v1`). The RAGAS library itself is available as a second backend
  (`--backend ragas`, optional `eval` extra) to cross-check a sample; it costs about 8 AI calls per question.

**System**

Research time, AI calls, tokens, searches and page fetches per topic, chat answer latency (p50, p95). Cost only from
a price table passed in; otherwise "price unknown", never guessed.

Every judge answer is cached by prompt, prompt version and model, so a re-run costs nothing and a changed prompt is
never answered from an old cache.

## 3. Results: version 1 against version 2

*Waiting for the E9 runs (`v1-final`, `v2-final`).* One table per metric family (v1, v2, difference) and the charts
in `docs/eval_charts/` go here.

## 4. Biggest failures

*Waiting for the E9 runs.* From the first real session (version 2 on three topics, superseded, see below) the
patterns to watch are:

- **Sentences that merge several sources.** A sentence stating three facts from two pages is "partial" for each page
  even when every fact is backed by one of them. Citation validity is strict about this; the hallucination rate,
  which accepts any supporting page, is not.
- **Pages read from search snippets.** Some sources were read from the search engine's text and have no saved page,
  so their citations cannot be checked ("no page"). They are counted apart; the "checkable" score leaves them out.

## 5. What the evaluation found so far

1. **A flaw in the evaluation itself, found and fixed.** The first real run cut every page to its first 12,000
   characters, so evidence deeper in long pages was never shown to the judge: for example the "62% to 37%" figure is
   at character 27,882 of the Wikipedia "Remote work" page, and that correct citation was judged "no". The judge now
   gets the matching parts of a long page (`citation-v2`); the first session's citation numbers are not used.
2. **Research agent issues seen while writing the expected answers** (the leaked notes and stray brackets are fixed in
   the research agent since 1 Dec 2026; the frozen reports keep them on purpose):
   internal working ids leak into report text (`(source_ids: ["P25"])`, `【P8】`, `"is_claim": true`, "according to
   S15") in 7 of the 22 new reports; stray brackets such as `[ [3]`; some sections fail and stay empty.
3. **Free-tier quotas shape the results.** When a quota runs out mid-run, sections fail (the first session's t05
   report had 2 of 5 sections). Both versions must therefore run under the same conditions, on days with fresh
   quotas; the runner stops cleanly and resumes.

## 6. Judge reliability (E8)

Round 1 (20 decisions from the first session): Claude's first reading agrees with the judge on 18 of 20 (90%):
citations 80%, coverage 100%, structure 100%. **This is provisional:** a team member must confirm every line in
`eval/judge_check.json`, and round 1 used the old citation input. Round 2 is picked from the final runs. The numbers
in this report are trusted only at 80% or more overall and for every kind, confirmed by a person.

## 7. Limits

- 10 comparison topics and 90 chat questions: enough to see large differences, not small ones.
- The judge is an AI model of the same family as the writer; its reliability is measured (section 6), not assumed.
- Pages are saved once; a page that changed after the freeze is judged as it was then.
- Free tiers: rate limits can degrade a report; such topics are re-run, never mixed into a comparison.

## 8. The analysis agent: sentiment and recommendations (E11)

The measures above score the reports and the chat. E11 scores the analysis agent against careful people
(`eval/sentiment_eval.py`, `scripts/sentiment_check.py`, results in `eval/sentiment_check.md`):

- **Test set:** the 30 frozen topic reports: every section with text, every report as a whole, and 2 sources per
  report picked with a fixed seed (`eval/sentiment_labels.json`; texts to read in `eval/sentiment_booklet.md`).
- **Gold labels:** two people label every item on their own with the agent's five labels and its own definitions;
  their agreement is Cohen's kappa; where they differ they settle one label. Sections with a fixed "no information"
  text are left out (the agent labels them by rule).
- **Accuracy:** the agent's labels against the gold ones: accuracy, macro-F1 (every label counts equally) and a
  confusion table per kind, next to the "always the most common label" baseline the agent has to beat.
- **Stability:** the same reports analysed twice; the share of labels that change.
- **Recommendations:** the cached judge answers "is this item supported by the sections it names?" (prompt
  `recommendation-v1`); a person checks 20 of its decisions, as in section 6.
- Not done: a comparison with an off-the-shelf sentiment model (it would add a large dependency).
