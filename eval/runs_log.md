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
| t04 Global semiconductor supply chain | industry and supply chain | global, many organisations and countries; geopolitics |
| t09 Microplastics and human health | science and health | scientific evidence with real uncertainty; tests careful wording |
| t10 Small modular nuclear reactors | energy technology | E2's report had malformed citation brackets: does v2's self-check fix them? |
| t11 Impact of AI on software engineering jobs | technology and jobs | fast-moving, opinion-heavy sources |
| t16 EU AI Act obligations for startups | policy and regulation | legal dates, articles and penalties: exact facts to check |
| t19 Rust versus Go for backend services | comparison | a two-sided comparison with benchmark numbers |
| t20 History of India's Green Revolution | history | settled facts and people; little recent news |
| t21 Central bank interest rate decisions in 2026 | recent news | time-sensitive; E2's report had conflicting growth figures |
| t22 Is nuclear power a green energy source? | contested | a contested question; sources disagree |
| t24 Seaweed farming in Gujarat | niche, sparse information | little information online; tests the "no reliable information" path |
| t29 GLP-1 weight-loss drugs | health | E2's report leaked internal passage ids; does v2 catch it? |

## Settings (the same for v1 and v2)

- `python -m eval.run_eval --version v1|v2 --topics t01,t04,t09,t10,t11,t16,t19,t20,t21,t22,t24,t29
  --run-name v1-dec|v2-dec --resume --max-llm-calls 800 --rpm 10`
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
