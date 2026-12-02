# Integration: research agent + report chatbot

How the two halves were combined (27 Nov 2026), what was decided, what was fixed, and what is still open.

## Where it came from

| Part | Source | Notes |
| --- | --- | --- |
| Research agent, tools, API, UI, eval, analysis stubs, KB (T09) | Rishabh's GitHub repo, branch `feature/research-agent`, working tree copied as it was (see `PROVENANCE.txt`; most of the research agent was not committed yet) | Line endings converted from Windows (CRLF) to LF. His folder was only read, never changed. `.env` and `.git` were not copied. |
| Report chatbot ("ragbot") | The standalone chatbot project, tasks T0 to T8 plus `answer_question` | Now the package `app/chatbot/` |

## What changed

1. **The ragbot became the package `app/chatbot/`.** Every import was rewritten (`app.chat` to `app.chatbot.chat`, ...), so its names
   (`config`, `kb`, `api`, `tools`, `observability`) cannot collide with the research agent's. Its tests are in `tests/chatbot/`.
2. **One FastAPI app.** `app/api/main.py` mounts the research routes (`/api/research`) and the chatbot routes (`/api/sessions`,
   `/api/reports`, `/api/documents`) through `app.chatbot.main.mount_chatbot`. Bad-request errors for the chatbot's routes use
   `E_INVALID_INPUT` (the research agent's validation handler used to label every error as a topic error).
3. **One LLM setup.** `app/chatbot/chat/llm.py` now takes the model from `app/llm/provider.py` (Groq or Gemini from `.env`). The ragbot's
   own anthropic/openai/google switch is gone. The chat engine uses the other provider as a fallback when both
   are configured (tools are bound to each model separately).
4. **The hand-off.** The research agent's `deliver_to_kb` (in-process mode) now calls `app/chatbot/bridge.py`, which checks the report,
   saves it into the chatbot's knowledge base and report registry, and uses the same components as the chat endpoints
   (`deps.shared_components`: one embedding model, one Chroma client). The whole report is delivered every time, because citation
   numbers can change after a change request. Delivery problems become a warning on the research run, never a failed run.
5. **`/api/reports`** (first part of RAGBOT T11): save or replace a report, list, read, delete, with size limits and the standard error shape.
6. **Separate data folders.** The chatbot keeps its files in `data/chatbot/` (sessions, vectors, saved reports, sample company documents);
   its environment variables `CHATBOT_DATA_DIR` and `CHATBOT_CHECKPOINT_DB` cannot clash with the research agent's `CHECKPOINT_DB`.
7. **Dependencies added:** sentence-transformers (embeddings and reranker, brings torch), langchain-huggingface, langchain-chroma,
   langchain-text-splitters, rank-bm25, python-docx, python-multipart, numpy.
8. **Not carried over:** the ragbot's old HTML chat pages and static files (the Streamlit UI replaces them), and its `self_check.py`
   scaffold script. The original folder still has them.
9. **His skipped contract tests are on.** `tests/test_contract_research_to_kb.py` check 3 ("the chatbot answers from the report") was
   waiting for `answer_question`; it now runs against the chatbot for every sample in `contracts/samples/`.

## Fixes in the research agent code

| Finding (from his first sample report) | What was found | What was done |
| --- | --- | --- |
| Section 1 failed with "dropped_claims:12" | The number check handles ranges ("78-82 %"), special hyphens and thousands separators correctly (tested), so those are not the cause. The report only said how many claims were dropped, not why. | The writer now records the reasons as a section warning `drop_reasons:...` (the existing `dropped_claims:N` is unchanged, and the reasons stay out of the report-level warning list). The next run of that topic will show the cause. |
| Mixed hyphen characters | Models copy non-breaking hyphens (U+2011) from web pages | The writer converts them to plain hyphens (an en dash stays). Tested. |
| Repeated facts in sections 3 and 5; a method sentence cited as a fact; output tokens higher than input tokens | Writer prompt and planner behaviour; the token counter sums the provider's reported usage and Gemini counts thinking tokens as output | Not changed (design choices, not bugs): see "Open" |

## Checks

- `uv run pytest`: 1479 passed (the research agent's, the chatbot's, 10 integration tests, hardening, evaluation-runner and settings tests), 13 live tests deselected (they need API keys).
- `uv run python scripts/eval_report_chat.py` (45 questions, 4 reports) and `scripts/soak_report_chat.py` (135 asks, 4 threads, a report re-saved meanwhile): no errors, no leaks between reports.
- `uv run ruff check .`: clean.
- `uv run python scripts/integration_smoke.py`: real embeddings, Chroma, hybrid search and reranker (stand-in AI model, no cost) on the 4 sample
  reports in `contracts/samples/`: every report saved with a source on every fact-bearing chunk, every written section found by its title,
  off-topic questions refused without a model call, reports deleted cleanly.
- `uv run pytest --cov` : 96% (gate 90%). The UI is tested in mock mode (`tests/test_ui_flow.py`) and against the real API with stand-ins (`tests/integration/test_ui_real_api.py`).
- `tests/integration/`: a whole research run with the scripted fake web, delivered to the chatbot, then chat, refusal, a change request
  (re-delivery leaves exactly the final report: no stale or duplicate chunks), two reports never mixing, a broken knowledge base never failing
  the research run, and the one-app API.

## Open

1. **Two knowledge bases exist.** Deepanshu's `app/kb/` (T09: Chroma collection per report, fastembed) is untouched and still tested; chat and
   delivery use `app/chatbot/`. Decide with him whether to retire `app/kb/` or keep it as a second index; until then do not point anything new at it.
2. **First real run: done (27 Nov 2026).** One real topic end to end and the 45-question exam with the real model both pass (`docs/REPORT_CHAT.md`, "Real model"). Repeat `scripts/real_e2e.py` after big changes. Still to do: more real topics (at least 5) for the final tuning (T17).
3. **Chatbot tasks:** T9 to T16 and T18 are done (`docs/REPORT_CHAT.md`: flow, endpoints, error codes, settings, numbers). T17 (tune on real reports
   with the real model) waits for the AI key and at least 5 real reports; the offline sweep is in `docs/REPORT_CHAT.md`.
4. **Tune the refusal floor** (`RERANK_MIN_SCORE`) on real reports (T17): 0.005 to 0.02 refuses more unanswerable questions before the model at the price of rare
   wrong refusals. A question about a section that failed to write retrieves only weakly related text.
5. **Writer quality (for Rishabh):** repeated facts across sections, method text ("interviews were conducted") cited as a market fact, and the
   cause of the failed section 1 once `drop_reasons` is visible.
6. **First-question latency:** fixed by the start-up warm-up (2281 ms cold to 77 ms warmed).
7. **Streamlit UI** now talks to the real API: topic, outline (with goals and checks the API also enforces), progress, report, and a chat screen with sources
   (`ui/api_client.py`; `UI_USE_MOCK=1` for fake data). The Streamlit UI is replaced by the web app in `web/`, which has the analysis panel and the "Ask for a change" box (plan, confirm, only the affected sections rewritten).
8. **Analysis agent** (`app/agents/analysis/`) is built (D1 to D9: sentiment, recommendations, API, web panel, downloads); see `docs/ANALYSIS.md`.
