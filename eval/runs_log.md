# Evaluation runs log (E9)

The real v1 / v2 runs with `eval/run_eval.py`. Written before the first run; one entry is appended after every
session. Nothing in a metric, prompt or setting may change between the v1 and v2 runs; if it must, BOTH versions are
rerun for all topics and the reason is written here.

## Topics (chosen before running)

12 of the 30 topics. All 30 have frozen searches and pages from E2 (`eval/cache/research/`, 453 searches and 821
pages), so the choice is about spreading the kinds in `eval/topic_kinds.json`, one topic per kind where possible:

| Topic | Kind | Why this one |
|---|---|---|
| t01 State of electric two-wheelers in India | market and industry | the classic market topic; India-specific numbers and schemes |
| ~~t04 Global semiconductor supply chain~~ | industry and supply chain | dropped on 1 December (see below) |
| t09 Microplastics and human health | science and health | scientific evidence with real uncertainty; tests careful wording |
| t10 Small modular nuclear reactors | energy technology | E2's report had malformed citation brackets: does v2's self-check fix them? |
| ~~t11 Impact of AI on software engineering jobs~~ | technology and jobs | dropped on 1 December (see below) |
| t16 EU AI Act obligations for startups | policy and regulation | legal dates, articles and penalties: exact facts to check |
| t19 Rust versus Go for backend services | comparison | a two-sided comparison with benchmark numbers |
| t20 History of India's Green Revolution | history | settled facts and people; little recent news |
| t21 Central bank interest rate decisions in 2026 | recent news | time-sensitive; E2's report had conflicting growth figures |
| t22 Is nuclear power a green energy source? | contested | a contested question; sources disagree |
| t24 Seaweed farming in Gujarat | niche, sparse information | little information online; tests the "no reliable information" path |
| t29 GLP-1 weight-loss drugs | health | E2's report leaked internal passage ids; does v2 catch it? |

**Reduced to 10 topics on 1 December 2026, 13:30 IST, before any topic had finished** (so nothing was rerun or
lost), to finish within the day. Dropped: t04 (its kind overlaps t01's market and industry) and t11 (the most
opinion-heavy). The 10 keep the widest spread of kinds and the three topics chosen to test the self-check (t10, t21,
t29), and stay within the task's 10 to 15.

## Settings (the same for v1 and v2)

- `python -m eval.run_eval --version v1|v2 --topics t01,t09,t10,t16,t19,t20,t21,t22,t24,t29
  --run-name v1-dec|v2-dec --resume --max-llm-calls 300 --rpm 7 --research-model groq/openai/gpt-oss-120b`
  (sessions of 300 calls, resumed until done; v1 and v2 run side by side)
- Research: `cache_mode=readonly` on the frozen cache, through offline search and fetch stand-ins (a cache miss finds
  nothing; neither version fetches pages live). v1 = `verify_enabled=false`, v2 = `verify_enabled=true`; nothing
  else differs. v2's verifier still checks that cited links answer: that is part of the self-check.
- Models, each ONE model with no fallback, so a free-limit failure fails the topic (retried on resume) instead of
  quietly switching provider between v1 and v2: research `groq/openai/gpt-oss-120b` for every role
  (`--research-model`), chat `groq/openai/gpt-oss-20b` (the app's CHAT_LLM), judge `gemini/gemini-3.1-flash-lite`
  (the app's LLM_PROVIDER). Three separate free quotas; all three are written into each run file (`models`).
- Chat quality: RAGAS 0.4.4 (E6), with the judge model through the E1 cache and the chat's local embedding model.
- Cap: at most 800 AI calls per session (research, chat and judge together), paced at 10 per minute, at a time when
  nobody is using the app. The cap is never raised to force a session through.

## Sessions

### 1 December 2026, 11:20 IST: attempt stopped, nothing kept

- Started v1 on all 12 topics (cap 400). Gemini's daily free quota was already used up (by the E2 freeze the day
  before): the research agent fell back to Groq on its own, and the judge (Gemini only) would have failed.
- Stopped during t01's research, before any topic finished: no run file was written. About 15 research calls (Groq)
  were spent.
- Changed BEFORE any result existed: the runner now pins the research model (one model, no fallback), so v1 and v2
  can never be written by different models. Wait for Gemini's quota to reset (midnight US Pacific, 13:30 IST).

### 1 December 2026, 12:10 IST: v1 attempt with empty reports, discarded

- A new Gemini key was added (it worked). v1 ran 11 topics in about 2 minutes each; v2 was not started.
- Every report had 5 of 5 empty sections, 0 citations and 0 judge calls: the frozen cache is keyed by the exact query
  text, E2's queries were written by Gemini, the pinned research model (Groq) words them differently, and the offline
  search stand-in correctly returned nothing on a miss (about 55 misses per topic).
- About 260 research calls (Groq) were spent; no Gemini quota. The run file was set aside, not kept as a result.
- Fix (before any valid result): `FrozenSearch` answers a missed query with the hits of the most similar frozen search
  (Jaccard of content words >= 0.2, at least 2 shared), else nothing. Both versions read only E2's frozen material;
  the run file records exact misses, nearest matches and unmatched queries per topic.
- A one-topic check (t01, v1) then produced real reports (36 citations and claims judged) and was stopped to save
  quota. It showed the run is slower than planned (about 30 to 40 minutes a topic, mostly link checks and page reads
  through the polite reader, not the judge), so v1 and v2 now run side by side as two processes, each paced at 7 AI
  calls a minute (14 combined, under Gemini's per-minute limit; the judge was not waiting on its pacing).
- Gemini's free quota is 500 calls a day per project and model (`GenerateRequestsPerDayPerProjectPerModel-FreeTier`);
  a key from the same project shares it. A new key must come from a different Google project.

### 1 December 2026, 13:20 IST: v1 and v2 side by side; restarted at 13:30 with 10 topics

- Both were stopped during t01 (no topic finished) and restarted on the 10 topics above, side by side, sessions of
  300 calls each, resumed until done.

### 1 December 2026, 13:35 to 14:40 IST: Groq limits; nothing kept except v1 t01 (later redone)

- 13:37: research (Groq `openai/gpt-oss-120b`) reached the account's daily token limit (the discarded morning attempt
  had used most of it). A new key from the same Groq organisation also had no tokens left (limits are per
  organisation); a key from another account worked.
- 14:30: with v1 and v2 side by side, research went over Groq's 8,000 tokens a minute; a failing writing call left a
  section "could not be written" in v2's t01. Stopped before more such reports were saved. Changed, the same for both
  versions and before the remaining runs: `--research-rpm 1` (research paced on its own), `max_run_seconds` 3600,
  `section_concurrency` 1 and no prefetch (the agent's throttle refuses waits over 60 s), and a report with a failed
  or skipped section is saved as an error and redone. v1's and v2's t01 were removed and redone with these settings,
  so every kept run uses the same settings.

### 1 December 2026, 14:41 to 23:xx IST: the kept runs (v1 and v2 side by side)

- Groq keys ran out of daily tokens twice more (about 16:00 and 18:00); each time a key from a separate account was
  added, the runs stopped cleanly (topics marked error, nothing half-done kept) and resumed. Gemini keys: one per
  Google project (500 calls a day each); a new project's key was added at about 16:00 and 18:10.
- 15:58: the session's processes were orphaned when the Claude Code session ended; they kept running and were
  restarted on the new keys.
- From about 19:00, Gemini answered many calls with "503: high demand" and dropped connections; the long-running
  processes nearly stalled (4 judge answers in 90 minutes) and were restarted at 21:30 with fresh connections
  (valid answers are cached, only the in-progress research was redone).
- v1 finished all 10 topics at 21:54.
- Judge calls that failed with temporary errors were asked again with `scripts/refill_judge_gaps.py` (same reports,
  model and prompts; cached answers reused): v1 needed 7 new calls (t01: 6 citations and the structure score, t24: 1,
  t29: 2). One t01 claim changed from "unsupported" to "partly" (hallucination rate 0.032 to 0.0): its question had
  failed in the citation step during the run and was answered again; Gemini is not perfectly repeatable even at
  temperature 0. v2 gets the same refill when it is finished.
- v2 finished all 10 topics at 22:49. Its refill needed no new judge call (t21: 1 citation, answered from the cache).
- The comparison (`scripts/compare_runs.py v1-dec v2-dec` -> `eval/results/compare_v1_v2.md`), the charts
  (`scripts/make_eval_charts.py` -> `docs/eval_charts/`) and the report (`scripts/make_eval_report.py` ->
  `docs/EVALUATION_REPORT.md`) were all built from the two committed run files; no number in the report is typed by
  hand, and `tests/test_eval_report_tables.py` checks the committed report against the committed run files.
- `judge_calls` in these two run files is the session's running total, not a per-topic count (fixed in
  `eval/run_eval.py` for later runs); it is left out of the report.

### 2 December 2026: E8 round 2 fix prepared, rerun cancelled

- E8 round 2 was under 80% for citation support (4/6) and claim support (3/5). Revised prompts (citation-support-v2,
  claim-grounding-v2: judge meaning, not wording; "no" only when nothing backs the main point) and a number-aware
  excerpt window (for round 2 #6 and #11) were written and tested, and a re-judge of both runs started at 15:25 IST.
- The Gemini key stopped answering after about 45 judge calls (15:35; most likely its daily quota); the replacement key was refused
  (GoogleInvalidRequestError, no answer). The rerun was cancelled for time, every file was restored, and the reported
  numbers stay those of the v1 prompts. The judge cache keeps the ~45 v2 answers under their own prompt versions
  (never read by the v1 prompts). The evaluation report states the gap in its limits.
