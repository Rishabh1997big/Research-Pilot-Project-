# Evaluation runs log (E9)

## The topics (chosen before any run)

Ten topics from `eval/topics.json` whose pages were saved by the E2 freeze (`eval/cache/research/`), so version 1 and
version 2 read the same web. The 8 topics that reuse an older saved report (t02, t07, t17, t19, t23, t24, t27, t29)
have no saved pages and are left out. One topic per kind where possible:

| Topic | Kind (`topic_kinds.json`) | Why |
| --- | --- | --- |
| t01 State of electric two-wheelers in India | market and industry | numbers-heavy: many checkable figures |
| t04 Global semiconductor supply chain | industry and supply chain | many sources, global |
| t05 Remote and hybrid work after the pandemic | work and society | survey-style claims |
| t09 Microplastics and human health | science and health | scientific claims, easy to overstate |
| t10 Small modular nuclear reactors | energy technology | technical, its report showed leaked internal ids |
| t12 Millets revival in India | agriculture and policy | India-specific, policy |
| t16 EU AI Act obligations for startups | policy and regulation | legal text, precise obligations |
| t20 History of India's Green Revolution | history | settled facts, older sources |
| t21 Central bank interest rate decisions in 2026 | recent news | time-sensitive |
| t22 Is nuclear power a green energy source? | contested | sources disagree |

## Sessions

### Session 1: 30 Nov 2026 (version 2, 3 topics)

- Command: `uv run python -m eval.run_eval --version v2 --topics t01,t04,t05 --run-name v2-2026-11-30
  --max-llm-calls 120 --max-judge-calls 150`
- Done: t01, t04, t05 (3 of 10). AI calls: research 45, judge 39, plus the chat's answers.
- Limit stop: none from the runner, but the free tiers were nearly used up by the E2 freeze earlier the same day
  (368 calls): Gemini answered "exceeded your current quota" (daily limit) and Groq rate-limited, so the research
  writer fell back and retried. t05's report came out with only 2 of 5 sections written and 6 sources (11 AI calls
  instead of about 17).
- Decision: stop here for today. A version 1 run under these limits would partly measure rate-limit luck instead of
  the self-check, so both versions continue on a day with fresh quotas.
- Errors: none. Every null in the run file has its reason (searches/fetches not reported for a topic read fully from
  the saved pages; cost: "price unknown").

## Next sessions (fresh quotas; nobody using the app)

1. Re-run t05 for version 2 if its report is still thin: delete t05 from the run file, then the command below.
2. Version 2, the remaining topics:
   `uv run python -m eval.run_eval --version v2 --topics t01,t04,t05,t09,t10,t12,t16,t20,t21,t22 --run-name
   v2-2026-11-30 --max-llm-calls 250 --max-judge-calls 250 --resume`
3. Version 1, all ten (same pages, same models):
   `uv run python -m eval.run_eval --version v1 --topics t01,t04,t05,t09,t10,t12,t16,t20,t21,t22 --run-name
   v1-2026-11-30 --max-llm-calls 250 --max-judge-calls 250 --resume`
4. Repeat each command with `--resume` until it ends without "Stopped early", then
   `uv run python scripts/compare_runs.py v1-2026-11-30 v2-2026-11-30 --markdown docs/eval_comparison.md` and
   `uv run python scripts/make_eval_charts.py v1-2026-11-30 v2-2026-11-30`.

About 40 AI calls per topic and version (research 17, judge about 18, chat about 5): 10 topics x 2 versions is about
800 calls, so two days on the free tiers.
