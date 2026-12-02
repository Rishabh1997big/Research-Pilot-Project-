# Evaluation report: research agent v1 and v2, and the report chat

<!-- Generated: every table and every number in braces comes from eval/results/v1-dec.json and v2-dec.json (and their
     per-topic detail files) through scripts/make_eval_report.py. Edit the template, then run
     `uv run python scripts/make_eval_report.py v1-dec v2-dec`; tests/test_eval_report_tables.py checks every table. -->

## In short

- **The self-check (v2) cut the hallucination rate** from 0.087 to
  0.056 (fewer claims the cited pages do not support) and used more different
  websites (9.1 against 9.5 per report).
- **Its cost: research AI calls rose by +47% and research time by
  +55%** per topic (12.6 against
  18.5 calls, 664 s against 1030 s).
- **Coverage and structure stayed about the same** (coverage 0.94 against
  0.93, structure 4.3 against
  4.25 out of 5), and **citation validity did not improve overall**
  (0.527 against 0.518).
- **Both versions still make claims their sources do not support**, worst on the sparse topic (t24), the fast-moving
  one (t21) and, for v2, the contested one (t22) (section 4).
- These are 10 topics with one run per version, and the judge's negative answers look somewhat too strict
  (its check fell under the 80% bar for citation and claim support and the prompts were not revised; section 6):
  treat small differences as noise.

## 1. What was tested

**The two versions.** v1 is the research agent without its self-check; v2 is the same agent with the self-check (the
verifier, `verify_enabled=true`). Nothing else differs: a test checks that the two configurations differ only in
`verify_enabled` and `version_tag`.

**Topics.** 10 topics from `eval/topics.json`, one per kind (`eval/topic_kinds.json`), chosen before running and
listed with the reason for each in `eval/runs_log.md`: t01 electric two-wheelers in India (market and industry),
t09 microplastics and human health (science and health), t10 small modular nuclear reactors (energy technology),
t16 EU AI Act obligations for startups (policy and regulation), t19 Rust versus Go (comparison), t20 India's Green
Revolution (history), t21 central bank decisions in 2026 (recent news), t22 is nuclear power green? (contested),
t24 seaweed farming in Gujarat (niche, sparse information), t29 GLP-1 weight-loss drugs (health). The comparison uses
the 10 topics both versions finished.

**Chat questions.** 30 questions from `eval/qa_set.json`: 20 the report should answer, each with an expected answer
and the sections it comes from (written from the frozen reports in E2), and 10 the chat must refuse.

**Frozen pages.** Both versions read the same material: the searches and pages saved when the topic reports were
frozen in E2 (`eval/cache/research/`, 453 searches and 821 pages), read only, through offline stand-ins. A query not
in the cache word for word was answered with the most similar saved search; nothing was fetched from the web by
either version. (v2's self-check still checks that cited links answer: that is part of what it does.)

**Models**, each pinned with no fallback to another provider, so v1 and v2 were written and judged by the same models:
research `groq/openai/gpt-oss-120b` (every role), chat `groq/openai/gpt-oss-20b`, judge
`gemini/gemini-3.1-flash-lite`, temperature 0. RAGAS 0.4.4 for the chat metrics.

**Dates.** All runs were made on 1 December 2026; every session, limit and restart is in `eval/runs_log.md`.

## 2. How each metric works

**Citation validity.** Each (sentence, cited source) pair is one citation. It passes when the link still works and the
judge, reading the sentence and a fixed-length excerpt of the cited page, says the page supports it ("yes"; "partial"
does not pass). Blocked links and pages with no text are counted apart; the second score leaves them out.

**Hallucination rate.** Each sentence with a citation is a claim. The judge reads the claim with all the pages it cites
and says supported, partly or unsupported; the rate is unsupported claims divided by judged claims ("partly" is not
counted as unsupported).

**Coverage.** For each topic, 5 to 8 aspects a good report must cover were written before any run. The judge says which
aspects the report covers with at least one concrete fact; the score is covered aspects divided by all aspects.

**Source diversity.** Counted, not judged: the number of sources and of different websites, and the largest share of
the cited sources that come from one website.

**Structure.** One judge call per report with a fixed rubric for every score from 1 to 5, on four criteria: the order of
the sections, the clarity of the writing, no repetition between sections, and each section staying on its title.

**Chat metrics.** Each report goes into a temporary chat knowledge base and its questions are asked through the real
chat. Refusal recall: questions that must be refused and were. Wrong refusals: answerable questions that were refused.
Retrieval hit rate: answerable questions where an excerpt from an expected section reached the AI. The four RAGAS
numbers, on answered questions with an expected answer: faithfulness (the answer's statements are supported by the
excerpts), answer relevancy (it addresses the question), context precision (relevant excerpts come first) and context
recall (the expected answer's statements are in the excerpts).

**System numbers.** From the research run: time, AI calls, tokens, searches; the chat's answer time (p95). Cost is not
given: no price table was used, so it is recorded as "price unknown" rather than guessed.

## 3. Results

Every value is the mean over the 10 topics both versions finished; the difference is v2 minus v1. Charts are
in `docs/eval_charts/`.

### Citations and grounding

| Metric | v1 | v2 | Difference |
|---|---|---|---|
| Citation validity | 0.527 | 0.518 | -0.009 |
| Citation validity (checkable only) | 0.74 | 0.782 | +0.042 |
| Hallucination rate | 0.087 | 0.056 | -0.031 |

![Citations and grounding](eval_charts/citations.png)

Per topic kind:

| Kind: metric | v1 | v2 | Difference |
|---|---|---|---|
| comparison: Citation validity | 0.844 | 0.806 | -0.038 |
| comparison: Citation validity (checkable only) | 0.844 | 0.806 | -0.038 |
| comparison: Hallucination rate | 0 | 0.031 | +0.031 |
| contested: Citation validity | 0.265 | 0.194 | -0.071 |
| contested: Citation validity (checkable only) | 0.75 | 0.857 | +0.107 |
| contested: Hallucination rate | 0 | 0.143 | +0.143 |
| energy technology: Citation validity | 0.372 | 0.429 | +0.057 |
| energy technology: Citation validity (checkable only) | 0.679 | 0.72 | +0.041 |
| energy technology: Hallucination rate | 0.042 | 0.043 | +0.001 |
| health: Citation validity | 0.703 | 0.758 | +0.055 |
| health: Citation validity (checkable only) | 0.812 | 0.893 | +0.081 |
| health: Hallucination rate | 0.032 | 0 | -0.032 |
| history: Citation validity | 0.5 | 0.561 | +0.061 |
| history: Citation validity (checkable only) | 0.593 | 0.821 | +0.228 |
| history: Hallucination rate | 0.158 | 0 | -0.158 |
| market and industry: Citation validity | 0.73 | 0.545 | -0.185 |
| market and industry: Citation validity (checkable only) | 0.771 | 0.545 | -0.226 |
| market and industry: Hallucination rate | 0 | 0.08 | +0.08 |
| niche, sparse information: Citation validity | 0.116 | 0.167 | +0.051 |
| niche, sparse information: Citation validity (checkable only) | 0.5 | 0.857 | +0.357 |
| niche, sparse information: Hallucination rate | 0.333 | 0.143 | -0.19 |
| policy and regulation: Citation validity | 0.595 | 0.571 | -0.024 |
| policy and regulation: Citation validity (checkable only) | 0.88 | 0.714 | -0.166 |
| policy and regulation: Hallucination rate | 0.08 | 0.04 | -0.04 |
| recent news: Citation validity | 0.559 | 0.59 | +0.031 |
| recent news: Citation validity (checkable only) | 0.704 | 0.852 | +0.148 |
| recent news: Hallucination rate | 0.222 | 0.037 | -0.185 |
| science and health: Citation validity | 0.591 | 0.558 | -0.033 |
| science and health: Citation validity (checkable only) | 0.867 | 0.75 | -0.117 |
| science and health: Hallucination rate | 0 | 0.043 | +0.043 |

Of v1's 394 citations, 112 point to sites that refuse automated checks
(blocked), 8 are broken and 11 timed out; for v2 the numbers are
100, 2 and 10 of 369. That is why
the first citation score is much lower than the second: a blocked link counts against it. Unsupported claims:
16 of 360 in v1, 9 of 335 in
v2.

### Coverage and structure

| Metric | v1 | v2 | Difference |
|---|---|---|---|
| Coverage | 0.94 | 0.93 | -0.01 |
| Structure mean (1-5) | 4.3 | 4.25 | -0.05 |

![Coverage and structure](eval_charts/coverage.png)

| Metric | v1 | v2 | Difference |
|---|---|---|---|
| Logical order | 5 | 5 | 0 |
| Clarity | 4.8 | 4.7 | -0.1 |
| No repetition | 3.3 | 3.1 | -0.2 |
| Section focus | 4.1 | 4.2 | +0.1 |

Per topic kind:

| Kind: metric | v1 | v2 | Difference |
|---|---|---|---|
| comparison: Coverage | 1 | 1 | 0 |
| comparison: Structure mean (1-5) | 4.75 | 4.75 | 0 |
| contested: Coverage | 0.6 | 0.8 | +0.2 |
| contested: Structure mean (1-5) | 4.75 | 4.5 | -0.25 |
| energy technology: Coverage | 1 | 0.833 | -0.167 |
| energy technology: Structure mean (1-5) | 4.25 | 4 | -0.25 |
| health: Coverage | 0.8 | 1 | +0.2 |
| health: Structure mean (1-5) | 4.5 | 4.25 | -0.25 |
| history: Coverage | 1 | 1 | 0 |
| history: Structure mean (1-5) | 4.25 | 4.75 | +0.5 |
| market and industry: Coverage | 1 | 1 | 0 |
| market and industry: Structure mean (1-5) | 4 | 4.25 | +0.25 |
| niche, sparse information: Coverage | 1 | 1 | 0 |
| niche, sparse information: Structure mean (1-5) | 3.75 | 4 | +0.25 |
| policy and regulation: Coverage | 1 | 0.667 | -0.333 |
| policy and regulation: Structure mean (1-5) | 4.5 | 4 | -0.5 |
| recent news: Coverage | 1 | 1 | 0 |
| recent news: Structure mean (1-5) | 4 | 3.75 | -0.25 |
| science and health: Coverage | 1 | 1 | 0 |
| science and health: Structure mean (1-5) | 4.25 | 4.25 | 0 |

### Source diversity

| Metric | v1 | v2 | Difference |
|---|---|---|---|
| Sources | 9.5 | 9.7 | +0.2 |
| Domains | 9.1 | 9.5 | +0.4 |
| Largest share of one domain | 0.15 | 0.126 | -0.024 |

![Source diversity](eval_charts/sources.png)

### Chat quality

| Metric | v1 | v2 | Difference |
|---|---|---|---|
| Refusal recall | 1 | 1 | 0 |
| Wrong refusals | 0.15 | 0.1 | -0.05 |
| Retrieval hit rate | 0.7 | 0.7 | 0 |
| Faithfulness | 0.924 | 0.82 | -0.104 |
| Answer relevancy | 0.89 | 0.9 | +0.01 |
| Context precision | 0.269 | 0.213 | -0.056 |
| Context recall | 0.275 | 0.287 | +0.012 |

![Chat quality](eval_charts/chat.png)

The chat is the same in both versions; only the report it answers from differs. Every question that had to be refused
was refused in both versions (refusal recall 1); some answerable questions were
refused wrongly (0.15 in v1, 0.1 in v2). Context precision and recall are low in both for a reason that is not the chat's fault: the expected answers were
written from the frozen E2 reports, while each run writes a new report, so a fact in an expected answer is often not
in the new report at all. Read them as "how well the new report matches the old answers", not as retrieval quality;
the retrieval hit rate, faithfulness and answer relevancy are the better chat measures here.

### Time and cost

| Metric | v1 | v2 | Difference |
|---|---|---|---|
| Research time (s) | 664 | 1030 | +366 |
| Research AI calls | 12.6 | 18.5 | +5.9 |
| Chat answer time p95 (ms) | 8576 | 8754 | +178 |

![Time and cost](eval_charts/system.png)

## 4. The biggest failures

Real examples from the run's detail files (`eval/results/<run>/<topic>.json`):

- **An invented number (v2, t01).** "The market size reached $1.3 million in 2024, indicating a growing commercial base
  that attracts further investment", cited to Wikipedia's "Battery electric vehicle" page. The judge: the page "does
  not mention a market size of $1.3 million in 2024; it discusses sales figures for specific vehicle models in the
  millions of units". The self-check did not catch it.
- **Stakeholders the source never names (v1 and v2, t10).** Both versions write that the IAEA, the World Nuclear
  Association, the U.S. Department of Energy and the Nuclear Energy Agency are "identified" as major stakeholders,
  citing a physics explainer page that mentions none of them.
- **A sparse topic (t24, seaweed farming in Gujarat).** With little material, v1's report had the worst numbers of the
  run (citation validity 0.12, a third of its judged claims unsupported); v2's self-check removed much of that, but its
  citation validity stayed low.
- **Leaked internal ids.** Several reports carry the research agent's internal passage ids in the text, such as
  `(source_ids: ["P39"])`, next to the real `[n]` citations: a research agent bug first seen in E2.
- **A research agent claim that goes beyond its page (v1, t16).** "The regulatory stack can become a bottleneck for
  innovation, favouring incumbents..." cited to two pages that discuss the compliance burden but "not the impact on
  startups, the competitive advantage of incumbents, or the shifting of costs".

## 5. What the self-check (v2) changed

**Better:** fewer unsupported claims (hallucination rate 0.087 to
0.056, -0.031); the score on checkable citations
rose (0.74 to 0.782); slightly
more sources and websites per report. The clearest gains were on the topics with the weakest v1 reports: t21 (recent
news) and t24 (sparse information).

**Not better:** overall citation validity (0.527 to
0.518), coverage (0.94 to 0.93)
and structure (4.3 to 4.25) stayed about the same;
v2's chat faithfulness was lower (0.924 to 0.82).

**Cost:** 12.6 to 18.5 research AI calls per topic
(+47%) and 664 s to 1030 s of
research time (+55%).

**What was learned.** The self-check does what it is for, removing claims the pages do not support, and helps most where
the first draft is weakest; it does not make reports cover more or read better, and it does not fix invented specifics
it misses (the $1.3 million example). Whether its cost is worth it depends on how much an unsupported claim costs the
reader: for most topics both versions are close, for sparse or fast-moving topics v2 is clearly safer.

## 6. Limits

- **10 topics, one run each.** Enough to see the direction of the bigger differences, not to prove small ones.
  The research agent's AI calls are not perfectly repeatable, so a second run of the same version would differ a little.
- **The judge is an AI model.** Its decisions were checked in `eval/judge_check.md` (E8): a random sample of 20 agreed
  19 times (95%, every kind at least 80%); a second sample of 20 decisions where the judge found a problem agreed 16
  times (80%), with citation support 4 of 6 and claim support 3 of 5, all four disagreements saying the judge was too
  strict. **This is under the task list's 80% bar for those two kinds, and the prompts were not revised before
  reporting** (a revised prompt and rerun were prepared but cancelled for time). So citation validity is probably
  somewhat too low and the hallucination rate somewhat too high, for both versions alike: the v1/v2 comparison is
  affected less than the absolute numbers. Round 1 was reviewed in writing by a team member (one answer changed);
  round 2's answers were pre-filled by the assistant and signed off unchanged.
- **Excerpts can miss data tables.** The judge sees a fixed-length excerpt of each page (the part sharing the most words
  with the sentence). For a sentence made mostly of numbers this can miss the table that holds them (E8 round 2, #6
  and #11), so such sentences can be scored too low.
- **Smaller than planned.** The task list asked for 15 topics, 5 chat questions per topic of five kinds (answerable,
  follow-up, tricky, must-refuse, guardrail), LangSmith timings and sources per section. The evaluation used 10
  topics, 3 questions per topic (two answerable, one must-refuse; follow-up, tricky and guardrail questions were not
  written), the research agent's own timings (no LangSmith) and source counts per report, not per section.
- **Blocked pages.** Many sites refuse automated link checks; those citations count against the first citation score
  (section 3), which is why the second score leaves them out.
- **Free tiers.** Every model ran on a free tier. Groq's daily and per-minute limits and Gemini's daily limit and
  overload ("503: high demand") forced restarts and slowed the runs; nothing half-done was kept, and judge questions
  that failed with temporary errors were asked again on the same reports (`scripts/refill_judge_gaps.py`). One
  re-asked question changed its answer (Gemini is not perfectly repeatable at temperature 0); see `eval/runs_log.md`.
- **Chat context metrics.** Context precision and recall compare new reports with answers written from the old frozen
  reports (section 3), so they understate retrieval quality.
- **Judge calls per topic.** The runs recorded the judge's running total for a session instead of per topic, so judge
  calls are not reported; the runner records them per topic from now on.

## Key numbers and charts for the slides

1. Hallucination rate: 0.087 (v1) to 0.056
   (v2) with the self-check.
2. Research AI calls per topic: 12.6 to 18.5
   (+47%).
3. Research time per topic: 664 s to 1030 s
   (+55%).
4. Coverage: 0.94 to 0.93: the self-check does not add coverage.
5. Chat refusals: every question that had to be refused was refused (refusal recall
   1); wrong refusals 0.15 (v1) to
   0.1 (v2).

Charts for the slides: `docs/eval_charts/citations.png` (the quality gain) and `docs/eval_charts/system.png` (its cost).
