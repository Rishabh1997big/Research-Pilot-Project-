# Research agent: audit against the build spec

What was built for "Research Agent Tasks" (RA1 to RA19), where the code is, how it is tested, and every place where
the code differs from the spec and why. RA0 (this audit's first version) and RA20 (docs and README) were not part of
this round; the test fakes RA0 asks for were built with RA1, because every other task's tests need them.

Test suite (27 Nov 2026): 486 offline tests (483 pass, 3 skipped until the chatbot exists), passing three times in a
row; 13 live tests pass (`uv run pytest -m live`); `ruff check .` and `ruff check --select S` (bandit rules) are clean.

## Task status

| Task | Done | Code | Tests (tests/research/ unless noted) |
|---|---|---|---|
| RA1 Config, schemas, state, errors, events | yes | `config.py`, `schemas.py`, `state.py`, `errors.py`, `events.py` | `test_contracts.py`, `test_fakes.py` |
| RA2 LLM access layer | yes | `llm.py`, `budgets.py` | `test_llm.py` |
| RA3 Search tool | yes | `app/tools/search.py`, `app/tools/cache.py` | `test_search.py`, `test_search_live.py` |
| RA4 Reader tool | yes | `app/tools/netsafe.py`, `app/tools/reader.py`, `app/tools/cache.py` | `test_reader.py`, `test_reader_live.py` |
| RA5 Source registry and passages | yes | `registry.py`, `app/tools/passages.py` | `test_passages.py` |
| RA6 Triage and planner | yes | `nodes/triage.py`, `nodes/planner.py`, `prompts.py` | `test_planner.py` |
| RA7 Outline approval and checkpointer | yes | `nodes/outline_gate.py`, `checkpoint.py` | `test_outline_gate.py` |
| RA8 Section pipeline | yes | `nodes/section.py` | `test_section_pipeline.py` |
| RA9 Writer with enforced citations | yes | `nodes/writer.py` | `test_writer.py` |
| RA10 Graph, budgets, cancellation | yes | `graph.py`, `budgets.py`, `deps.py` | `test_graph.py` |
| RA11 Compiler and report JSON | yes | `nodes/compile.py`, `export.py`, `text.py` | `test_compile.py` |
| RA12 Verifier | yes | `nodes/verify.py`, `app/tools/urlcheck.py` | `test_verify.py` |
| RA13 Change requests | yes | `nodes/change.py` | `test_change.py` |
| RA14 Runner | yes | `runner.py` | `test_runner.py` |
| RA15 API | yes | `app/api/research.py`, `app/api/main.py` | `test_api.py` |
| RA16 Delivery to the chatbot, analysis hand-off | yes | `export.py` (`deliver_to_kb`, `sections_for_analysis`), `app/kb/schema.py`, `app/kb/ingest.py` | `test_export_delivery.py` |
| RA17 Metrics, tracing, evaluation entry point | yes | `evaluate.py`, `graph.py` (`config_for`), `scripts/research_compare.py` | `test_metrics.py` |
| RA18 Edge cases and safety | yes (one test per table row) | fixes across the modules | `test_edge_cases.py` |
| RA19 Golden, contract, property tests, smoke script | yes, except the coverage gate | `tests/research/golden/`, `contracts/samples/`, `scripts/research_smoke.py` | `test_golden.py`, `test_report_contract.py`, `test_properties.py`, `tests/test_contract_research_to_kb.py` |

Paths without a folder are in `app/agents/research/`.

**Not done:** the RA19 coverage gate needs `pytest-cov`, a new dependency, which was not added without approval. Add it
with `uv add --dev pytest-cov` and run `uv run pytest --cov=app/agents --cov=app/tools`.

## Differences from the spec, and why

**Layout and data**
1. **`app/` package layout** (`app/agents/research`, `app/tools`, `app/api`), not the spec's top-level `agents/`,
   `tools/`, `api/`. The repo already used `app/`; the team decided to keep it.
2. **State values are plain dicts** (`Model.model_dump()`), validated with the Pydantic models at node boundaries. The
   SQLite checkpointer can then restore any run without deserialising our classes.
3. **Extra fields.** `SectionState` has `fix_rounds` (verifier re-research) and `word_target` (change requests).
   `ResearchConfig` also has `checkpoint_db`, `runs_db`, `kb_url`, `kb_api_key` and `llm_<role>`. The KB URL is
   `RA_KB_URL`, not `KB_URL`, like every other setting.
4. **The knowledge base ingests the exported report JSON** (Report Contract Freeze), not the research state:
   `app/kb/schema.py` holds the chatbot's `Report` model (unknown keys ignored). Long report ids get a hash in their
   Chroma collection name, because the contract allows 64 characters and Chroma 63.

**Ids, determinism and the registry**

5. **One locked `SourceRegistry` per run.** `register()` is the pure function the spec asks for. Sections run in
   parallel threads, and two of them must never hand out the same `S#`, so the graph applies `register()` under a
   lock. As a result the raw `S#` order follows the order in which sections finish. The exported text does not
   change, because display numbers `[n]` follow the text (checked by `test_parallel_sections_give_the_same_report_text`).
   Golden files and the v1/v2 comparison of raw hashes use `section_concurrency=1`.
6. **LangGraph reserves `metadata["run_id"]`.** With it set, LangGraph treats a call as a replay and ignores new input,
   so a change request silently did nothing. The run id is traced as `research_run_id` instead.
7. **A new run forgets any in-process registry or duplicate detector left by an earlier run with the same id.**

**Search and reading**

8. **Own BM25, not `rank-bm25`** (team decision; no new dependency, the same scoring).
9. **`BLOCKED_DOMAINS` also has `tavily.com`.** In testing, Tavily returned its own company-database pages.
10. **`search_many` skips a query that fails** and raises `SearchUnavailable` only when every query failed.
11. **`fetch_page` checks only the URL itself** (scheme, credentials, localhost, literal IPs). `HttpFetcher` checks the
    resolved addresses before every request and after every redirect, so unit tests never make DNS requests.
12. **The User-Agent is always honest** ("ResearchPilot/0.1 (student project; +READER_CONTACT)"). The old fallback
    to a browser User-Agent was removed (rule R12).
13. **Bot-check phrases are only looked for in the title and in pages under 2,000 characters.** Long real articles
    mention "captcha" or "access denied".
14. **The read-only cache ignores the TTL.** The evaluation reads a frozen cache.
15. **The duplicate detector does not flag the same URL found by a second section.** The registry gives it its
    existing source id, and that section picks its own passages. Only copies at another URL are duplicates.
16. **Injection patterns are narrower** for "act as", "disregard" and "you are now": they only match when aimed at an
    AI. Plain sentences such as "batteries act as a buffer" are kept (tested).

**Planning, writing, verifying, changing**

17. **The spec conflicts with itself on 2-character topics.** RA6 says they are invalid; RA18 says "AI" needs
    clarification. `min_topic_chars=3` wins.
18. **The planner prompt is verbatim.** Typographic dashes are made plain; words about the plan are removed from the
    title ("Research Report Plan: ..."). Years are removed from search queries in RA8 (the model's years are often
    out of date). A provider outage during planning ends the run with `E_LLM_UNAVAILABLE`.
19. **A section that runs out of budget midway is finished with what it read** (written, warning `budget_exceeded`).
    A batch keeps the pages fetched before the limit. Sections that start after the time or a call limit ran out are
    skipped.
20. **Change requests are three nodes** (`change` → `change_confirm` → `change_apply`). The LLM classification runs
    before the confirmation pause and is never repeated on resume (rule R6).
21. **The verifier treats `sections_to_verify = None` as all sections and `[]` as none** (structural changes). If the
    verifier LLM fails, claims stay unchecked and do not count as failed (no needless re-research).
22. **`resume()` also retries `failed` runs**, not only `interrupted` ones: the checkpoint is kept for that (RA14
    step 3).
23. **SSE keeps a stream open, with keep-alives, while a run waits for a person.** It ends after `done` or
    `cancelled`, a terminal status, or a client disconnect.
24. **Request validation errors keep the friendly body.** They become `{"detail": {"code", "message"}}`, with the
    code chosen by route (topic, outline, change).
25. **Prompt braces are escaped** in `prompts.py` for `str.format`; the text is otherwise as in the spec.

**Removed**

26. **The old settings `SEARCH_CACHE`, `PAGE_CACHE`, `search_cache_dir` and `page_cache_dir` are gone.** The research
    agent caches in `data/research_cache` (`RA_CACHE_MODE`). The old folders `data/search_cache` and
    `data/page_cache` are no longer read and can be deleted. `.env.example` lists the common `RA_*` settings.

## Open points for the team

- **README and `docs/architecture.md`** (RA20) still describe the old graph (plan → search → read) and the old caches.
- **`docs/t11-outline-approval.md`** describes the T11 resume format `{"sections": [...]}`. The approval is now
  `{"action": "approve" | "revise" | "cancel", "outline", "note"}` (spec RA7).
- **The Streamlit UI** (`ui/api_client.py`, T10) calls the proposed `/research` routes. The API is now
  `/api/research` (spec 3.7), and outline items need a `goal`.
- **Contract check 3** (the chatbot answers from the report) is skipped until `answer_question` exists (T14, T19). The
  chatbot owner still has to add the two edge samples (1 source, 25 sources) to `contracts/samples/`.

## Live smoke run (RA19)

`uv run python scripts/research_smoke.py --topic "Electric two-wheelers in India" --auto-approve`, with the default
caps (40 LLM calls, 25 page fetches), the verifier on and the page cache off. Groq hit its tokens-per-minute limit and
the provider layer fell back to Gemini, as designed. The run reached the fetch cap during section 4, which was
finished with the pages it had read.

```
Run 4702fabf55b0: completed_with_warnings

Title: Research Report Plan: Electric Two-Wheelers in India      (the title prefix is now removed, see 18)

Outline and sections:
  1. Market Context and Evolution [written]
     Two‑wheelers account for more than 70% of all vehicles on Indian roads [1]. Sales of electric two‑wheelers jumped from 156,199 in 2021 to 630,894 in 2022 [2]. In FY2022, they made up 63% of all EV sal
  2. Key Drivers and Stakeholders [written]
     Electric two‑wheelers accounted for about 6.1% of total Indian two‑wheeler sales in 2025, up from under 1% in 2021 [5]. The market is propelled by policy incentives, fuel‑cost arbitrage and rapid tech
  3. Competitive Landscape [written]
     The Indian electric two‑wheeler landscape is being reshaped by five powerful trends that span product, infrastructure, and business model innovation [5]. The Indian electric two‑wheeler competitive la
  4. Challenges and Risks [written]
     India’s EV transition is not limited to passenger cars, indicating that electric two‑wheelers are also part of the shift [9]. The primary charging options for electric two‑wheelers in India are AC cha
  5. Future Outlook and Opportunities [written]
     The optimistic scenario for India’s electric two‑wheelers by 2030 envisions over 40% penetration and sales above 5 million units, backed by a strong recycling ecosystem and global export leadership [1

Sources:
  [1] verified   https://cleanmobilityshift.com/market-trends/electric-two-wheeler-market-in-india-ownership-models-and-consumer-preferences
  [2] verified   https://ijetrm.com/issues/files/Jun-2025-25-1750873240-JUNE72.pdf
  [3] verified   https://supertechev.com/government-policies-on-e-scooters-what-you-need-to-know
  [4] verified   https://risewisecapital.com/charging-stations-for-2-wheeler-ev
  [5] verified   https://imarcgroup.com/india-electric-two-wheeler-market
  [6] verified   https://ijsser.org/2023files/ijsser_08__203.pdf
  [7] verified   https://argusmedia.com/en/news-and-insights/latest-market-news/2776087-india-revises-ev-incentives-to-focus-on-performance
  [8] verified   https://emobility.academy/ae/en/blog/india-electric-two-wheeler-market-share-top-players-new-entrants-competitive-trends
  [9] verified   https://evindiaexpo.in/blog/ev-charging-infrastructure-india-2026
  [10] verified   https://diyguru.org/guide/future-of-electric-two-wheelers-in-india-2026-2030?lang=hi
  [11] verified   https://jameelmotors.com/en/insights/partners-in-indias-e-mobility-revolution
  [12] verified   https://cp-catapult.s3.amazonaws.com/uploads/2022/05/The-India-Electric-Vehicle-Opportunity-Market-Entry-Toolkit.pdf

Warnings: [
  "section s4: not researched because the time or cost limit was reached",   (now "research stopped early ...")
  "section s4: based on a single source",
  "budget_exceeded"
]
Verification: {"enabled": true, "claims_total": 51, "supported": 50, "partial": 0, "dropped": 1}
Metrics: {"llm_calls": 20.0, "input_tokens": 21964.0, "output_tokens": 26329.0, "claims_total": 51.0, "claims_dropped": 0.0,
          "searches": 15.0, "fetches": 25.0, "pages_failed": 9.0, "pages_ok": 16.0, "sources": 14.0, "passages": 60.0,
          "latency_s": 280.422}
Estimated cost: unknown (no RA_PRICE_TABLE)

OK: the report passes the contract and every cited URL was read in this run.
```
