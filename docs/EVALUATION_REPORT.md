# Evaluation report (Module 4)

Status, 2 Dec 2026: **the method is complete and tested, and the version 1 against version 2 comparison is done on 8
topics.** The comparison was planned on 10 topics; the free AI tiers (Gemini's daily limit and Groq's 200,000
tokens a day, with Gemini overloaded much of the time) stopped the last two (t21, t22) before both versions finished
them, and the team closed the comparison at the 8 topics both versions finished. Every number below comes from the
committed run files `eval/results/runs/v1-final.json` and `v2-final.json` (`scripts/compare_runs.py`, full tables in
`docs/eval_comparison.md`, charts in `docs/eval_charts/`).

## 1. What is tested

| Part | What | Where |
| --- | --- | --- |
| Topics | 30 test topics of 27 kinds (market, policy, science, history, recent news, contested, niche, ...), each with 5 or 6 aspects a good report must cover | `eval/topics.json`, `eval/topic_kinds.json` |
| Frozen reports | One real report per topic, frozen on 30 Nov 2026 (22 new, 8 reused) | `eval/fixtures/topic_reports/` |
| Chat questions | 90: two answerable and one to refuse per topic; every answer written from the frozen report, with the sections it uses (15 questions rewritten where the report did not cover them) | `eval/qa_set.json` |
| Versions | v1: the research agent without its self-check; v2: with it. Same models, temperature 0, and the same saved web pages (read only) | `eval/config.py` |
| Comparison topics | 10 of the 22 new topics, one per kind where possible, chosen before any run; 8 finished in both versions (t01, t04, t05, t09, t10, t12, t16, t20) | `eval/runs_log.md` |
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

Research time, AI calls, tokens, searches and page fetches per topic, chat answer latency (p50, p95). Cost is
estimated from the tokens and the paid list prices in `eval/prices.json` (with their sources) by
`scripts/estimate_cost.py` (`docs/eval_cost.md`); as the runs do not record which provider answered each call, it is
a range from the cheaper to the dearer model. Never guessed: no price table, no cost.

Every judge answer is cached by prompt, prompt version and model, so a re-run costs nothing and a changed prompt is
never answered from an old cache.

## 3. Results: version 1 against version 2

Means over the 8 topics finished in both versions. v1 = without the self-check, v2 = with it.

> **Not a clean comparison yet (PR #30 review, 2026-12-02).** These runs (`v1-final`, `v2-final`) were made before
> the runner was fixed: a page or search missing from the saved cache was fetched live, and a failing AI call could
> switch from Gemini to Groq without the run file saying which model answered. The runner now uses the "frozen" cache
> (no live pages or searches) and no spare provider (one model, named in the run file); see section 7. Until both
> versions are run again with it, the differences below cannot be pinned on the self-check.

| Measure | v1 | v2 | Difference |
| --- | --- | --- | --- |
| Hallucination rate (claims no cited page supports) | 2.63% | 2.55% | -0.08 points |
| Citation validity (all citations) | 61.47% | 63.12% | +1.65 points |
| Citation validity (checkable citations only) | 78.6% | 77.9% | -0.8 points |
| Repeated sentences per report | 0.25 | 0 | -0.25 |
| Coverage of the expected aspects | 92.9% | 79.2% | -13.7 points |
| Structure (1 to 5) | 4.47 | 4.34 | -0.13 |
| Sources / domains per report | 13.0 / 11.6 | 13.5 / 12.1 | +0.5 / +0.5 |
| Chat: correct refusals | 100% | 100% | 0 |
| Chat: wrong refusals | 0% | 6.3% | +6.3 points (1 question of 16) |
| Chat: retrieval hit rate (not valid here, see section 4) | 100% | 68.8% | -31.3 points |
| Chat: faithfulness | 100% | 97.9% | -2.1 points |
| AI calls per report | 12.0 | 17.3 | +44% |
| Research time per report | 35.5 s | 78.3 s | x 2.2 |
| Input / output tokens per report | 11,506 / 3,448 | 20,412 / 5,704 | +77% / +65% |
| Estimated research cost per report (paid list prices; the project paid 0 on free tiers) | $0.0038 to $0.0080 | $0.0065 to $0.0137 | +71% |

Per topic, v2 had the lower hallucination rate on 3 topics (t01, t04, t12) and the higher one on 5; the better
citation validity on 6 and the worse on 2 (t04, t10); lower coverage on 4 (t05, t09, t12, t16), equal on 3.

**What it means.** On these topics the self-check did not make the reports measurably more accurate: without it the
writer's own rule ("no citation, no claim", enforced in code) already keeps unsupported claims near 2.6%, so the
verifier had little to remove. It did remove every repeated sentence and nudged citation validity up, but it cost 44%
more AI calls and more than twice the time, and its deletions cost coverage: in t05 and t12 whole aspects
disappeared. The chat refused every question it had to refuse on both kinds of report; on v2's t20 report it refused
one answerable question (the fact was not in that report). With 8 topics and 2 to 3 chat questions per topic these
differences are indicative, not proven; one question moves a topic's chat score by 33 to 50 points.

![Report metrics](eval_charts/report_metrics.svg)
![Chat metrics](eval_charts/chatbot_metrics.svg)

## 4. Biggest failures

- **The self-check deletes too much.** A claim judged "no" is re-cited or dropped, and a section that loses more
  than 40% of its claims is rewritten once with "facts the sources state explicitly". On t05 (remote work) v2 covered
  2 of 6 expected aspects (v1: 4 of 6) and on t12 (millets) 3 of 6 (v1: 6 of 6). A softer rule (keep "partial",
  mark it weak instead of dropping) is the obvious next experiment.
- **Sentences that merge several sources.** Citation validity is about 62% for both versions because a sentence
  stating three facts from two pages is "partial" for each page even when every fact is backed by one of them; the
  hallucination rate, which accepts any supporting page, stays under 3%. Lowest: t04 (semiconductors), v2 43.9%.
- **Pages read from search snippets.** Some sources were read from the search engine's text and have no saved page,
  so their citations cannot be checked; the "checkable" score (about 78%) leaves them out.
- **A flaw in the evaluation: retrieval hit rate on new reports.** A question's expected sections were written from
  the frozen report, but E9 researches a new report each time, and the same fact can sit in another section there.
  So on v2's t05 and t09 the chat answered both questions correctly and still scored a hit rate of 0. The hit rate
  is valid on the frozen reports (the 346-question chat exam), not in the v1/v2 comparison; a fix is to judge
  "did an excerpt contain the expected facts" instead of matching section ids.
- **Measurement gaps, recorded with their reason.** v1 t10: the judge's coverage answer was unreadable (coverage
  null) and both answerable chat answers came back empty, so its chat-quality measures are null. Searches and fetches
  were not reported for t01 and t20.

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
   report had 2 of 5 sections). The runner therefore stops cleanly on a limit and redoes the topic for both versions
   on resume, so a rate-limited report never enters the comparison; the cost was two topics that could not finish.
4. **The self-check is not worth its cost in its current form** (section 3): same hallucination rate, small citation
   gain, 44% more AI calls, twice the time, and lower coverage.

## 6. Judge reliability (E8)

Round 1 (20 decisions from the first session): Claude's first reading agrees with the judge on 18 of 20 (90%):
citations 80%, coverage 100%, structure 100%. **This is provisional:** a team member must confirm every line in
`eval/judge_check.json`, and round 1 used the old citation input. Round 2 is picked from the final runs. The numbers
in this report are trusted only at 80% or more overall and for every kind, confirmed by a person.

**Status (2026-12-02): E8 is not done.** No team member has confirmed or signed the Person answers; round 2 has no
result; and round 1 judged citations with prompt citation-v1, which has since been replaced (citation-v2), so its
citation agreement says nothing about the judge used now. Still to do: re-judge round 1's citations with citation-v2,
run round 2 on the new final runs, and have a team member confirm every Person answer and sign `eval/judge_check.md`.

## 7. Limits

- 8 comparison topics (10 planned) and 2 to 3 chat questions per topic: enough to see large differences (cost,
  time, coverage), not small ones (hallucination, citations).
- "Read only" cache is not "offline": a search or page missing from the saved cache is fetched live, so v1 and v2
  saw nearly, not exactly, the same web (they ran minutes apart on each topic; most topics made some live searches).
  Fixed in the runner (PR #30 review): v1 and v2 now use the "frozen" cache, where a missing page or search is a miss
  (counted as `frozen_misses`), and the judge no longer fetches pages live. The runs in section 3 predate this.
- The models could switch mid-run: with both providers set up, a failing call went to the other one (Gemini to
  Groq) and the run file did not record which answered. Fixed in the runner: the spare provider is off (LLM_SPARE),
  so one model answers every call, and the run file names every research role's model. The runs in section 3
  predate this.
- One version of each topic was run: the research agent is not fully repeatable even at temperature 0, so a single
  topic's difference can be chance.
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
