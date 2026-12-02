# ResearchPilot: guide for Claude Code and new developers

A multi-agent research assistant: topic -> outline (human approves) -> cited report -> analysis -> chat with the report -> evaluation.
Read `README.md` for setup (and `docs/EASY_GUIDE.md` for the whole flow in plain words) and `docs/INTEGRATION.md` for how the two halves were combined and what is still open.

## Layout

| Path | What | Tests |
| --- | --- | --- |
| `app/agents/research/` | Research agent (LangGraph): triage, planner, outline gate, sections, writer, compile, verify, change requests, runner | `tests/research/` |
| `app/tools/` | Search, reader, passages, cache, SSRF guard, URL check | `tests/research/` |
| `app/chatbot/` | Report chatbot: chat engine, guardrails, router, vector store with filters, report ingestion, sessions, `/api/reports` | `tests/chatbot/` |
| `app/chatbot/bridge.py` | The hand-off: research agent delivery -> chatbot knowledge base | `tests/integration/` |
| `app/llm/` | The ONE LLM provider layer (Groq / Gemini). The chatbot uses it too | `tests/test_llm_*.py` |
| `app/kb/` | Deepanshu's first knowledge base (T09). Not used by chat; see `docs/INTEGRATION.md` Open 1 | `tests/test_kb_*.py` |
| `app/export/` | Report downloads: PDF, Word, Markdown (`docs/DOWNLOADS.md`) | `tests/test_export.py` |
| `app/api/main.py` | The one FastAPI app (research + chatbot routes) | `tests/integration/` |
| `app/agents/analysis/`, `app/api/analysis.py` | Analysis agent (D1 to D9): sentiment and recommendations, own graph, `/api/analysis` (`docs/ANALYSIS.md`) | `tests/analysis/`, `tests/test_analysis_api.py` |
| `eval/` | Evaluation (E1 to E11): frozen test set, cached AI judge, report and chat metrics, v1/v2 runner, sentiment check (`docs/EVALUATION_REPORT.md`, `eval/runs_log.md`) | `tests/eval/`, `tests/test_eval_datasets.py` |
| `ui/` | Streamlit UI (replaced by `web/`) | |
| `contracts/samples/` | Report exports from the research agent; every file is checked by `tests/test_contract_research_to_kb.py` | |
| `docs/tasks/` | The three task lists (chatbot, research agent, analysis + evaluation) | |

## Commands (always through uv)

```bash
uv run pytest                          # all offline tests (live tests need keys: uv run pytest -m live)
uv run ruff check .                    # lint (line length 120)
uv run python scripts/integration_smoke.py   # real search stack on the sample reports, no AI calls
uv run uvicorn app.api.main:app     # the API
uv run streamlit run ui/streamlit_app.py     # the UI
```

## Rules that keep it working

1. **The report format is frozen** (Report Contract Freeze; `docs/tasks/RAGBOT_TASKS.md` section 3.2): numeric `[n]` citations only, source ids 1 to N,
   every `[n]` has a source, fixed texts for empty sections. A change needs both owners and the shared contract test (`tests/test_contract_research_to_kb.py`).
2. **Report mode is opt in.** A chat is in report mode only when its session has a `report_id`. Ordinary chats must behave exactly as before.
3. **Pass new arguments only when they have a value** (`report_id`, `filters`): older fakes and engines implement the old signatures.
4. **Never invent sources.** A cited page must have been fetched; "no citation, no claim" is enforced in code (`nodes/writer.py`).
5. **Fail soft.** A failing page, section, optional step or knowledge base must not fail a run; record a warning.
6. **No raw errors to users:** `{"detail": {"code": "E_...", "message": "..."}}`.
7. **Tests use fakes, no network, no keys.** Never read, print or commit `.env`.
8. **Run `uv run pytest` and `uv run ruff check .` before every merge.** Each person works on a branch in their own area; nothing goes straight to `main`.

## Status (2 Dec 2026)

Done: research agent RA1 to RA19 (his audit: `docs/RESEARCH_AGENT_AUDIT.md`); chatbot T0 to T16 and T18 (how it works: `docs/REPORT_CHAT.md`); the hand-off
between them; the analysis agent D1 to D9 (`docs/ANALYSIS.md`); the evaluation E1 to E11 with the v1 against v2 results (`docs/EVALUATION_REPORT.md`); 2357 offline tests, coverage 96% (27 Nov); the web app in `web/` runs on the real API. Docs index: `docs/README.md`. Waiting for the AI key and real reports: chatbot T17 (final tuning). Open work and known issues: `docs/INTEGRATION.md` ("Open"). Change history of the chatbot work (every task, every decision):
the "Ragbot Change Log" document (shared by the user).

## Handing a task to an assistant

> Read `CLAUDE.md` and the shared sections of the task file, then implement ONLY task X of `docs/tasks/<file>.md`. Add the tests it lists, run
> `uv run pytest` and `uv run ruff check .`, and report files changed, tests added and anything that did not match the real code.
