# ResearchPilot architecture

Owner: Rishabh (T30). Rewritten 27 Nov 2026 to match the combined project (the first version described only the early
plan, search and read steps). Where this page and the code disagree, the code is right; each section names its code.

## The system in one picture

```mermaid
graph LR
    UI[Streamlit UI<br/>ui/] -->|HTTP| API[FastAPI app<br/>app/api/main.py]
    API --> RUN[Research runner<br/>app/agents/research/runner.py]
    RUN --> GRAPH[Research graph<br/>LangGraph + SQLite checkpoints]
    GRAPH --> TOOLS[Search and page reader<br/>app/tools/]
    GRAPH --> LLM[LLM provider layer<br/>app/llm/provider.py: Groq or Gemini]
    GRAPH -->|finished report| BRIDGE[app/chatbot/bridge.py]
    BRIDGE --> KB[(Report knowledge base<br/>chunks + embeddings + saved report)]
    API --> CHAT[Report chatbot<br/>app/chatbot/]
    CHAT --> KB
    CHAT --> LLM
```

One process, one app (`uvicorn app.api.main:app`, one worker). The research routes live under `/api/research`, the chatbot routes
under `/api/sessions`, `/api/reports` and `/api/documents`. Both halves use the same LLM settings (`LLM_PROVIDER`, `GROQ_*`,
`GEMINI_*` in `.env`). Why they are separate packages and how they were joined: `docs/INTEGRATION.md`. The chatbot's own flow,
endpoints, error codes and settings: `docs/REPORT_CHAT.md`.

## A research run, start to finish

1. The UI sends a topic: `POST /api/research`. The runner returns at once (`queued`) and works in a background thread; the UI follows
   with `GET /api/research/{run_id}` (or the `/events` stream).
2. The graph plans an outline and **pauses** for the user (status `awaiting_outline`). The user edits and approves in the UI
   (`POST .../outline` with `approve`, `revise` or `cancel`).
3. Each section is researched in parallel, then compiled into one report, verified and finalized.
4. The finished report is delivered to the chatbot's knowledge base (`RA_KB_MODE=inprocess`), so the user can chat with it.
5. Later change requests ("shorten section 2") re-run only the affected sections and deliver the whole report again.

## Research graph

Code: `app/agents/research/graph.py` (the docstring there is the source of truth). Nodes in `app/agents/research/nodes/`.

```mermaid
graph TD
    START([start]) --> triage
    triage -->|ok| planner
    triage -->|needs clarification, refused, invalid| END1([end])
    planner --> outline_gate
    outline_gate -->|revise| planner
    outline_gate -->|approved| dispatch
    dispatch -->|one branch per section| section_worker
    section_worker --> compile
    compile -->|verify on| verify --> finalize --> END2([end])
    compile -->|verify off| finalize
    START -->|a change request is waiting| change --> change_confirm --> change_apply --> dispatch
```

| Node | What it does |
| --- | --- |
| `triage` | Rejects empty, too short or too long topics, links and repeated characters without a model call (`precheck`), then asks one model call about vague or unsafe topics |
| `planner` | Topic to an outline of 3 to 8 sections, each with a goal and subtopics |
| `outline_gate` | Human-in-the-loop pause (`interrupt`): approve (optionally edited), revise with a note, or cancel. A bad decision comes back with reasons |
| `dispatch` | Fans out one `section_worker` per section to run |
| `section_worker` | Per section: queries, web search, page reading, passage picking, then the writer. A failure turns only that section into `failed`; running out of budget turns it into `skipped` |
| `compile` | Joins the sections, renumbers citations, builds the report JSON (the shared contract) |
| `verify` | Checks written claims against their sources (optional, `RA_VERIFY_ENABLED`) |
| `finalize` | Sets the final status, stores the report, delivers it to the chatbot |
| `change`, `change_confirm`, `change_apply` | A change request: classify it, ask the user to confirm when it is big, re-run only the affected sections |

Hard limits (time, model calls, pages, change requests per run) are checked before work starts, so a run always ends with a report
(`completed_with_warnings`) or a clear error. Cancelling keeps the sections that were finished.

## State

Code: `app/agents/research/state.py`. Plain dicts and lists, so the SQLite checkpointer can save a run and resume it after a restart.

| Key | Reducer | Purpose |
| --- | --- | --- |
| `topic`, `clean_topic`, `title`, `status`, `error`, `triage` | replace | The run's identity and outcome |
| `outline`, `outline_approved`, `outline_revisions`, `outline_errors`, `revision_note`, `section_id_counter` | replace (counter: max) | The outline and its review |
| `sections` | merge by section id (None removes) | Each section's queries, passages, sources, text, status. Branches return only their own section |
| `sources`, `sources_counter`, `passages_counter` | merge by id, max | Source registry (`S1`, `S2`, ...) and id counters: ids are never reused |
| `sections_to_run`, `sections_to_verify`, `section_plans` | replace | What the next pass works on, and how |
| `report`, `version`, `removed_sources`, `verification` | replace | The exported report and its version history |
| `change_text`, `change_requests`, `pending_plan`, `versions`, `change_record` | replace | Change requests |
| `warnings` | add unique | Run and section notes (for example `dropped_claims:3`) |
| `metrics` | sum | Model calls, searches, pages fetched, tokens |
| `cancelled` | replace | Set when the user cancels |

Why it looks like this: a section holds everything it needs, so a change request re-runs only some sections; a passage keeps its source
id from the moment a page is read, so every written claim can point at a source; ids are handed out in one sequential step, so parallel
branches never collide.

## The report contract

Code: `app/agents/research/export.py` (`validate_report_json`), checked on the chatbot side by `app/chatbot/kb/schema.py`. The frozen
fields are in `docs/tasks/RAGBOT_TASKS.md` section 3 and `contracts/samples/`: `report_id`, `title`, `sections` (`section_id`, `index`,
`title`, `text`, `status`), `sources` (`id`, `url`, `title`, `status`), numeric citation markers `[1]`, and the fixed texts for sections
without information. Extra fields are allowed and ignored. A contract test runs every sample through the chatbot
(`tests/test_contract_research_to_kb.py`).

## Where data lives

| What | Where |
| --- | --- |
| Runs and events | `data/research_runs.sqlite` (research runner) |
| Graph checkpoints (resume after restart) | `data/research_checkpoints.sqlite` |
| Web page cache | `data/research_cache/` |
| Chatbot sessions, vectors, saved reports, sample documents | `data/chatbot/` (`CHATBOT_DATA_DIR`) |

## Safety and errors

Every API error is `{"detail": {"code": "E_...", "message": "<plain English>"}}`. No traceback, exception name, prompt or key reaches a
response; the details are logged under a short ref that the message also carries. Pages are fetched with address checks (`app/tools/netsafe.py`:
no private networks, no redirects into them). Page text and report text are treated as data, never as instructions (the chatbot flags
instruction-like text in chunks and its guardrails block injection attempts). An optional `API_KEY` protects all routes.
