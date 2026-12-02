# Evaluation report: research agent v1 and v2, and the report chat

<!-- Generated: every table and every number in braces comes from eval/results/v1-dec.json and v2-dec.json (and their
     per-topic detail files) through scripts/make_eval_report.py. Edit the template, then run
     `uv run python scripts/make_eval_report.py v1-dec v2-dec`; tests/test_eval_report_tables.py checks every table. -->

## In short

- **The self-check (v2) cut the hallucination rate** from {{V1:report_metrics.hallucination_rate}} to
  {{V2:report_metrics.hallucination_rate}} (fewer claims the cited pages do not support) and used more different
  websites ({{V1:report_metrics.domains}} against {{V2:report_metrics.domains}} per report).
- **Its cost: research AI calls rose by {{PCT:system_metrics.llm_calls}} and research time by
  {{PCT:system_metrics.latency_s}}** per topic ({{V1:system_metrics.llm_calls}} against
  {{V2:system_metrics.llm_calls}} calls, {{V1:system_metrics.latency_s}} s against {{V2:system_metrics.latency_s}} s).
- **Coverage and structure stayed about the same** (coverage {{V1:report_metrics.coverage}} against
  {{V2:report_metrics.coverage}}, structure {{V1:report_metrics.structure_mean}} against
  {{V2:report_metrics.structure_mean}} out of 5), and **citation validity did not improve overall**
  ({{V1:report_metrics.citation_validity}} against {{V2:report_metrics.citation_validity}}).
- **Both versions still make claims their sources do not support**, worst on the sparse topic (t24), the fast-moving
  one (t21) and, for v2, the contested one (t22) (section 4).
- These are {{TOPICS}} topics with one run per version, and the judge's negative answers look somewhat too strict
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
the {{TOPICS}} topics both versions finished.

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

Every value is the mean over the {{TOPICS}} topics both versions finished; the difference is v2 minus v1. Charts are
in `docs/eval_charts/`.

### Citations and grounding

{{TABLE:citations}}

![Citations and grounding](eval_charts/citations.png)

Per topic kind:

{{KIND:citations}}

Of v1's {{COUNT:v1.citations}} citations, {{COUNT:v1.link_blocked}} point to sites that refuse automated checks
(blocked), {{COUNT:v1.link_broken}} are broken and {{COUNT:v1.link_timeout}} timed out; for v2 the numbers are
{{COUNT:v2.link_blocked}}, {{COUNT:v2.link_broken}} and {{COUNT:v2.link_timeout}} of {{COUNT:v2.citations}}. That is why
the first citation score is much lower than the second: a blocked link counts against it. Unsupported claims:
{{COUNT:v1.claim_unsupported}} of {{COUNT:v1.claims}} in v1, {{COUNT:v2.claim_unsupported}} of {{COUNT:v2.claims}} in
v2.

### Coverage and structure

{{TABLE:coverage}}

![Coverage and structure](eval_charts/coverage.png)

{{TABLE:structure}}

Per topic kind:

{{KIND:coverage}}

### Source diversity

{{TABLE:sources}}

![Source diversity](eval_charts/sources.png)

### Chat quality

{{TABLE:chat}}

![Chat quality](eval_charts/chat.png)

The chat is the same in both versions; only the report it answers from differs. Every question that had to be refused
was refused in both versions (refusal recall {{V1:chatbot_metrics.refusal_recall}}); some answerable questions were
refused wrongly ({{V1:chatbot_metrics.wrong_refusal_rate}} in v1, {{V2:chatbot_metrics.wrong_refusal_rate}} in v2). Context precision and recall are low in both for a reason that is not the chat's fault: the expected answers were
written from the frozen E2 reports, while each run writes a new report, so a fact in an expected answer is often not
in the new report at all. Read them as "how well the new report matches the old answers", not as retrieval quality;
the retrieval hit rate, faithfulness and answer relevancy are the better chat measures here.

### Time and cost

{{TABLE:system}}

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

**Better:** fewer unsupported claims (hallucination rate {{V1:report_metrics.hallucination_rate}} to
{{V2:report_metrics.hallucination_rate}}, {{DIFF:report_metrics.hallucination_rate}}); the score on checkable citations
rose ({{V1:report_metrics.citation_validity_checked}} to {{V2:report_metrics.citation_validity_checked}}); slightly
more sources and websites per report. The clearest gains were on the topics with the weakest v1 reports: t21 (recent
news) and t24 (sparse information).

**Not better:** overall citation validity ({{V1:report_metrics.citation_validity}} to
{{V2:report_metrics.citation_validity}}), coverage ({{V1:report_metrics.coverage}} to {{V2:report_metrics.coverage}})
and structure ({{V1:report_metrics.structure_mean}} to {{V2:report_metrics.structure_mean}}) stayed about the same;
v2's chat faithfulness was lower ({{V1:chatbot_metrics.faithfulness}} to {{V2:chatbot_metrics.faithfulness}}).

**Cost:** {{V1:system_metrics.llm_calls}} to {{V2:system_metrics.llm_calls}} research AI calls per topic
({{PCT:system_metrics.llm_calls}}) and {{V1:system_metrics.latency_s}} s to {{V2:system_metrics.latency_s}} s of
research time ({{PCT:system_metrics.latency_s}}).

**What was learned.** The self-check does what it is for, removing claims the pages do not support, and helps most where
the first draft is weakest; it does not make reports cover more or read better, and it does not fix invented specifics
it misses (the $1.3 million example). Whether its cost is worth it depends on how much an unsupported claim costs the
reader: for most topics both versions are close, for sparse or fast-moving topics v2 is clearly safer.

## 6. Limits

- **{{TOPICS}} topics, one run each.** Enough to see the direction of the bigger differences, not to prove small ones.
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

1. Hallucination rate: {{V1:report_metrics.hallucination_rate}} (v1) to {{V2:report_metrics.hallucination_rate}}
   (v2) with the self-check.
2. Research AI calls per topic: {{V1:system_metrics.llm_calls}} to {{V2:system_metrics.llm_calls}}
   ({{PCT:system_metrics.llm_calls}}).
3. Research time per topic: {{V1:system_metrics.latency_s}} s to {{V2:system_metrics.latency_s}} s
   ({{PCT:system_metrics.latency_s}}).
4. Coverage: {{V1:report_metrics.coverage}} to {{V2:report_metrics.coverage}}: the self-check does not add coverage.
5. Chat refusals: every question that had to be refused was refused (refusal recall
   {{V1:chatbot_metrics.refusal_recall}}); wrong refusals {{V1:chatbot_metrics.wrong_refusal_rate}} (v1) to
   {{V2:chatbot_metrics.wrong_refusal_rate}} (v2).

Charts for the slides: `docs/eval_charts/citations.png` (the quality gain) and `docs/eval_charts/system.png` (its cost).
