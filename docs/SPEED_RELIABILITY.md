# Speed and reliability (tasks A1 to A5)

Status on 29 Nov 2026: all five tasks are done, tested offline and checked with real runs. Nothing in the report
format, the citations or the chat answers changed; the changes only act when an AI service or web search is slow,
busy or down.

## What each task changed

| Task | What it does now | Where |
| --- | --- | --- |
| A1 Faster switch to the backup AI | With a backup set, the main AI gets 30 s (chat: 20 s) instead of 60 s and is not retried: any provider error (503, 504, 429, timeout, connection) goes to the backup at once. After 2 errors in a minute the main AI is skipped for 60 s (a used-up daily quota: 10 minutes). Web search skips a provider after 2 failed searches in a row, for that report. | `app/llm/health.py`, `app/llm/provider.py`, `app/tools/search.py` |
| A2 Wait and retry on per-minute limits | When neither AI could answer, a section's writing and the fact-check wait and try once more instead of failing. The wait is the time the provider asked for ("try again in 6.5s", Retry-After), kept between 2 and 20 s; 8 s when it said nothing. No retry when the report is out of time. | `app/llm/health.py` (`suggested_wait`), `app/agents/research/graph.py`, `app/agents/research/nodes/verify.py` |
| A3 Sections failing when Groq writes them | Cause: Groq's gpt-oss models cite the passage (`"P8"`) instead of its source (`"S3"`), so every sentence counted as unsourced and the section was removed. A passage id of the same section now counts as that passage's source (one exact lookup, nothing invented); `s3` and `[S3]` are accepted too. Unknown ids and wrong numbers are still dropped. | `app/agents/research/nodes/writer.py` (`cited_source_ids`) |
| A4 Pace AI calls per provider | Calls are counted per model over the last minute. A main AI without room sends the call to the backup at once; the backup waits up to 20 s for room. Groq is paced by default (its response headers give 8,000 tokens a minute for openai/gpt-oss-120b; we use 7,000 and 30 requests). Gemini sends no limits, so it is not paced unless set. | `app/llm/pacing.py`, `app/config.py`, `.env.example` |
| A5 Measure speed again | Same 3 topics measured several times (below). | `scripts/measure_research.py` |

Also added on the way: `GET /health/ai` shows which AI services are set up and which model is being skipped right now
(no keys); the web app keeps `/app?run=<id>` in the address, so a page reload or a server restart finds the report again.

## Settings (`.env`, all optional)

| Setting | Default | Meaning |
| --- | --- | --- |
| `GROQ_RPM`, `GROQ_TPM` | 30, 7000 | Groq requests and tokens per minute to stay under (0 = not paced) |
| `GEMINI_RPM`, `GEMINI_TPM` | 0, 0 | Gemini limits (off: Gemini does not publish them in its replies) |

On a paid plan, raise the numbers or set them to 0.

## Measurements (real runs, cache off, outline approved after 15 s of reading)

Targets agreed earlier: first section within 30 s of approving the outline, full report within 100 s.

| Run | First section | Full report | Words | Claims verified | Groq 429s |
| --- | --- | --- | --- | --- | --- |
| 28 Nov baseline (t17, t19) | 24 s | 55 s | 662 to 759 | 100% | 0 |
| 29 Nov morning, before A2 to A4 (t27, t17, t19) | 6 to 20 s | 35 to 52 s | 316 to 749 | t19: 6 of 12 | 9 |
| 29 Nov, Groq writing, before the A3 fix (t19) | 10 s | 44 s | 328 | 16 of 16 (2 sections lost) | 3 |
| 29 Nov, Groq writing, after the A3 fix (t19) | 9 s | 21 s | 535 | 24 of 24 (no section lost) | 0 |
| 29 Nov, after all fixes (t27, t17, t19) | 3 to 14 s | 41 to 59 s | 360 to 778 | 16 of 17, 33 of 33, 29 of 29 | 0 |

In the last round Gemini was unwell (quota refusals and hanging calls); every report still finished on the backup,
well inside the targets. Each Gemini hang cost up to 30 s before the switch, which explains the slightly longer totals.

Chat: a search takes about 43 ms; real answers took 0.7 to 1.5 s. The full topic, report and chat check
(`scripts/real_e2e.py`) passed after the changes.

## How it was checked

- Offline: the whole test suite passes (new tests in `tests/test_llm_health.py`, `tests/test_llm_pacing.py`,
  `tests/test_ai_health_route.py`, and in the research and chat test files); ruff is clean.
- Web app: TypeScript check, ESLint and the production build pass; a real browser run reloaded the page while a report
  was being written and on the finished report.
- Real runs: the measurements above, a forced-outage test (main AI unreachable: answered by the backup in 1 to 2.5 s,
  skipped from the third call on), and `scripts/real_e2e.py`.

## Known limits

- A Gemini call that hangs still costs up to 30 s before the backup answers (then Gemini is skipped for 60 s).
- Gemini's "quota exceeded" message looks the same for per-minute and daily limits, so a used-up daily quota is
  retried every 60 s (each retry fails fast).
- Pacing uses estimated token counts (characters / 4 plus 600 for the reply); the margin under Groq's 8,000 covers it.
