# Report chat: how it works, how to run it, how it was tuned

The chatbot half of ResearchPilot (`app/chatbot/`). It answers questions about ONE saved research report, names the section and source link
for every answer, says "not in the report" instead of guessing, and never shows a raw error. Task history: `docs/tasks/RAGBOT_TASKS.md`.

## Flow

```text
research agent --PUT /api/reports/{id} (or bridge.ingest_research_report)--> checks the report -> chunks it (per section) -> embeddings -> vector store
                                                                              + saved copy in the report registry
user question --> input checks (private data, injection, out of scope, blank = 422)
              --> follow-up rewritten into a standalone question (uses the chat history; never adds the report's topic)
              --> search ONLY this report: meaning search + exact-word search merged, then the cross-encoder reranker;
                  with chat history the question is searched AS TYPED and AS REWRITTEN and the results merged, so a bad
                  rewrite can never hide the section that answers (exact-word search also reads section titles)
              --> a WHOLE-REPORT question (compare, conflicts, disagree, summarise, key findings, overview...) skips
                  the search and gets the whole report in reading order (max 16 chunks): no single passage answers it,
                  so the reranker would score every passage below its floor (routing.is_report_wide, _whole_report);
                  the AI also gets REPORT_WIDE_INSTRUCTIONS: compare figures side by side, explain differences in
                  period or scope, and say "nothing conflicts" instead of the not-found reply
              --> a question ABOUT THE REPORT (how many sources, which sections/websites, how reliable) gets the
                  "About this report" card, built from the chunks' metadata at question time (chat/report_card.py)
              --> a question that ASSUMES A CLAIM ("Why does the report say X?") gets the whole report and
                  REPORT_PREMISE_INSTRUCTIONS: check the claim first, "The report does not say that; it says ..."
              --> typos and shorthand ("markt", "helthcare", "cos") are fixed against the report's own words, never
                  touching real English words (chat/spelling.py + chat/data/english_words.txt), and searched too;
                  a 1-3 word phrase is also searched as "What does the report say about ...?"; only when nothing is
                  found AND the question has a word that is neither in the report nor English, the AI rewrites it
                  once (a clean unanswerable question still gets the fixed reply with no AI call)
              --> best chunk below the relevance floor? -> fixed reply "This is not in the report."  (no AI call)
              --> excerpts [E1]..[En] + rules -> the AI model -> answer with [E#] markers
              --> checks: unknown [E#] removed, numbers/words must appear in the excerpts (GUARDRAIL),
                  optional sentence-by-sentence claim check (REPORT_CLAIM_CHECK)
              --> answer + sources (section, title, links); both messages saved in the session
```

Every failure on that path becomes a friendly message: `<plain English> (code E_..., ref xxxxxxxx)`. The details (never shown) are in the log under the same ref.

## Endpoints

| Route | What it does |
| --- | --- |
| `PUT /api/reports/{id}` | Save or replace a whole report (the exported report JSON). Limits: 30 sections, 200 sources, 60,000 characters per section, 400,000 per report |
| `PUT /api/reports/{id}/sections/{section_id}` | Replace or add one section (`{"section": {...}, "sources": [full list]}`); only that section is re-embedded. After a change that renumbers citations, save the whole report instead |
| `GET /api/reports`, `GET /api/reports/{id}` | Saved reports and their status (sections, chunks, times) |
| `DELETE /api/reports/{id}` | Remove its chunks and its copy (fine if it does not exist) |
| `POST /api/sessions` | `{"report_id": "..."}` creates a chat about that report (404 `E_REPORT_NOT_FOUND` if unknown) |
| `POST /api/sessions/{id}/messages` | Ask (1 to 8000 characters, not blank). 409 `E_REPORT_NOT_INGESTED` if the report was deleted |
| `POST /api/sessions/{id}/messages/stream` | The same, as a stream (`token`, `reset`, `done` events) |

Errors are always `{"detail": {"code": "E_...", "message": "..."}}`.

| Code | Meaning |
| --- | --- |
| `E_INVALID_INPUT` | The request or the report breaks the contract (422), or is too big (413) |
| `E_REPORT_NOT_FOUND` / `E_REPORT_NOT_INGESTED` | Unknown report (404) / report no longer in the knowledge base (409) |
| `E_UNAUTHORIZED` / `E_RATE_LIMITED` | Missing or wrong `X-API-Key` (401) / too many requests, with `Retry-After` (429) |
| `E_LLM_RATE_LIMIT`, `E_LLM_TIMEOUT`, `E_LLM_AUTH`, `E_LLM_UNAVAILABLE` | The AI service says slow down / took too long / key problem / is down |
| `E_RETRIEVAL`, `E_STORE`, `E_INTERNAL` | Searching the report failed / the knowledge base is unavailable / anything else |

## Settings (`.env`, all optional; template: `.env.example`)

| Setting | Default | Effect |
| --- | --- | --- |
| `GRAPH_ROUTER` | `true` | Needed for the guaranteed "not in the report" reply. The start-up log warns when it is off |
| `GUARDRAIL` | `warn` | `off`, `warn` (add a note) or `block` for answers whose numbers or words are not in the excerpts |
| `REPORT_CLAIM_CHECK` | `off` | `warn`, `strip` or `block`: one extra AI call per answer checks each sentence against the excerpts |
| `QUERY_REWRITE` | `true` | Rewrite follow-ups ("and its cost?") into standalone questions (report chats always do) |
| `HYBRID_SEARCH`, `RERANK_MODEL`, `RERANK_KEEP`, `RERANK_MIN_SCORE` | `true`, MiniLM cross-encoder, `3`, `0.0005` | Search mix, reranker (empty = off), excerpts sent, relevance floor |
| `REPORT_CHUNK_STRATEGY/SIZE/OVERLAP` | `recursive`, `800`, `100` | How a report is split (invalid values stop start-up with a message naming the setting) |
| `CHATBOT_WARMUP` | `true` | Load the models in the background at start-up |
| `API_KEY`, `RATE_LIMIT_PER_MINUTE` | empty, `0` | Protect the chatbot routes (off when empty / 0) |
| `CHATBOT_DATA_DIR` | `data/chatbot` | Sessions, vectors, saved reports |

The chat model comes from the team's single provider layer (`LLM_PROVIDER`, `GROQ_*`, `GEMINI_*`). When both providers are configured, the other one is used as the
fallback if the first fails.

## Numbers

Latency (`scripts/measure_latency.py`, real embeddings and reranker, no AI call): first search after start-up 2281 ms cold, 77 ms after warm-up; afterwards p50 about
45 ms, p95 about 64 ms. The AI call comes on top.

Evaluation (`scripts/eval_report_chat.py`, stand-in model, 45 questions on 4 reports, defaults): wrong refusals 0.00, retrieval hit rate 1.00, facts in the
excerpts 1.00, zero errors. Refusal recall 0.43 counts only refusals decided before the model: questions the report simply lacks an answer to are refused by the
real model, so that number needs `--real-llm`. 

Real model (27 Nov 2026, Groq `openai/gpt-oss-120b`, same 45 questions, `--real-llm --max-calls 60`, defaults): refusal recall **1.00** (14 of 14 must-refuse
questions refused, including the prompt-injection and in-domain-but-absent ones), wrong refusals **0.00**, right section found **1.00**, every expected fact in the
answer **1.00**, zero errors. Latency per question: p50 2.6 s, p95 6.5 s (including the model). Two things the real model showed that the stand-in could not:
it writes citations as `【E1】` (full-width brackets; now normalised to `[E1]` before clean-up) and puts no-break spaces inside "71 percent" (the exam now matches
facts ignoring that). A full real run (`scripts/real_e2e.py`, topic "Solid-state batteries for electric vehicles", 3 sections): 171 s, 13 model calls, 9 searches,
16 pages fetched, 10 sources, contract valid, 34 of 36 claims verified (1 partial, 1 dropped), all 3 sections written, chat answers in 2 to 5 s with section and
links; the France question and a prompt-injection attempt were refused. Groq's on-demand plan has a tokens-per-minute limit: right after a research run,
chat answers waited 12 to 20 s for it. With both providers configured, the chat's primary model no longer retries (the SDK would sleep the whole wait): it hands
over to the spare at once (`CHAT_RETRIES_WITH_SPARE = 0`).

Retrieval sweep (`scripts/tune_retrieval.py`, one setting changed at a time, same 45 questions):

| Setting | Values tried | Result |
| --- | --- | --- |
| `REPORT_CHUNK_SIZE` | 500 / **800** / 1200 | 1200 loses a fact in the answer (0.94); 500 is no better than 800 and slower (p50 39 ms vs 28 ms). Keep 800 |
| `REPORT_CHUNK_OVERLAP` | 50 / **100** / 200 | No difference on these reports. Keep 100 |
| `RERANK_KEEP` | 2 / **3** / 4 / 5 | No difference in hits (all 1.00). Keep 3: fewest tokens |
| `RERANK_MODEL` | reranker / off | Off: refusal recall drops from 0.43 to 0.29 for 13 ms less. Keep it on |
| `HYBRID_SEARCH` | on / off | No difference on these small reports. Keep on (exact numbers and names help on long reports) |
| `RERANK_MIN_SCORE` | 0 / **0.0005** / 0.005 / 0.02 / 0.05 | Refusal recall 0.29 / 0.43 / 0.64 / 0.71 / 0.71. No wrong refusals up to 0.02; at 0.05 one answerable question is refused (hit rate 0.97) |

One change came out of the tuning work itself: the reranker now reads a report chunk with its section title in front, like the embedder
(`rerank_text` in `vectordb/reranker.py`). Without it, questions that match a section by topic but not by its exact words scored below the floor and were
refused wrongly (5 failures in the real-stack smoke test on two invented samples, all fixed), and a floor of 0.005 cost one wrong refusal; with it 0.005 and
0.02 cost none.

Decision: defaults stay for now. A floor of 0.005 is the recommended candidate (refusal recall 0.43 to 0.64 with no wrong refusals, and 10 times below the value
that starts to hurt), but only one real report exists so far. Re-run the sweep with `--real-llm` on at least 5 real reports (RAGBOT T17), then set `RERANK_MIN_SCORE`.

Soak (`scripts/soak_report_chat.py`): 45 questions x 3 rounds, 4 threads, a background thread re-saving a report 41 times meanwhile: 0 errors, no source from another
report, identical refusal decisions in every round; p50 227 ms and p95 320 ms under that load.

## Known limits

- Run `uvicorn` with ONE worker: sessions, the rate limiter and the vector store files are not safe to share between processes.
- The claim check, the guardrail and the "not in the report" decision cannot be fully judged without the real model: the offline evaluation uses a stand-in.
- Report chats only clean up invented `[E#]` markers when a post-answer check is on (`GUARDRAIL` warn/block or the claim check). The default `.env` has them on.
- A section the research agent could not write says "No reliable information found for this section."; a question about it retrieves only weakly related text.
- Whitespace-only messages are rejected (422); nothing else about a question's content is limited beyond the checks above.

## Checks to run

```text
uv run pytest                          # everything offline (1400+ tests)
uv run pytest -m contract              # the chatbot's public contract
uv run ruff check .
uv run python scripts/integration_smoke.py        # real search stack on the sample reports
uv run python scripts/eval_report_chat.py         # question fixtures, deterministic metrics
uv run python scripts/soak_report_chat.py         # load and isolation
```
