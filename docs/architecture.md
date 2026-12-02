# ResearchPilot architecture

Owner: Rishabh (T30). Rewritten 27 Nov 2026 to match the combined project (the first version described only the early
plan, search and read steps); the web app, the analysis agent (Module 2) and the evaluation (Module 4) were added on
1 Dec 2026. Where this page and the code disagree, the code is right; each section names its code.

## The system in one picture

```mermaid
graph LR
    WEB[Web app<br/>web/ Next.js] -->|HTTP, /api proxy| API[FastAPI app<br/>app/api/main.py]
    API --> RUN[Research runner<br/>app/agents/research/runner.py]
    RUN --> GRAPH[Research graph<br/>LangGraph + SQLite checkpoints]
    GRAPH --> TOOLS[Search and page reader<br/>app/tools/]
    GRAPH --> LLM[LLM provider layer<br/>app/llm/provider.py: Groq or Gemini]
    GRAPH -->|finished report| BRIDGE[app/chatbot/bridge.py]
    BRIDGE --> KB[(Report knowledge base<br/>chunks + embeddings + saved report)]
    API --> CHAT[Report chatbot<br/>app/chatbot/]
    CHAT --> KB
    CHAT --> LLM
    API --> ANALYSIS[Analysis agent<br/>app/agents/analysis/: its own graph]
    ANALYSIS --> LLM
    API --> EXPORT[Downloads<br/>app/export/: PDF, Word, Markdown]
    EVAL[Evaluation<br/>eval/: scripts, not a route] -.->|runs the research agent and the chat, reads only| GRAPH
    EVAL -.-> CHAT
```

One process, one app (`uvicorn app.api.main:app`, one worker). The research routes live under `/api/research` (with the downloads at
`/api/research/{run_id}/report/download`), the chatbot routes under `/api/sessions`, `/api/reports` and `/api/documents`, the analysis
under `/api/analysis`, accounts under `/api/auth` and `/api/account` (owner-only access when `ACCOUNTS_REQUIRED=true`:
`app/api/access.py`). The web app in `web/` is the user interface; the older Streamlit UI in `ui/` is kept but no longer the main one. Both halves use the same LLM settings (`LLM_PROVIDER`, `GROQ_*`,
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

## Analysis agent (Module 2)

Code: `app/agents/analysis/` (the `graph.py` docstring is the source of truth), API in `app/api/analysis.py`, output format in
`docs/ANALYSIS.md`. It reads a finished report and writes one analysis: the sentiment of each section, of each source and of the
whole report, and recommendations (takeaways, opportunities, risks, next steps).

```mermaid
graph TD
    START([start]) --> load
    load -->|one branch per section, at most 4 at a time| section
    load -->|no sections| sources
    section --> sources
    sources --> overall --> recommendations --> finalize --> END([end])
```

| Node | What it does | AI calls |
| --- | --- | --- |
| `load` | The report as plain sections: text without `[n]`, the sources each section cites, empty sections flagged (`input.py`) | none |
| `section` | One label per section: positive, negative, neutral, mixed or not enough text, with a short reason and its evidence sources | 1 per section with content |
| `sources` | How each source is used, judged from the sentences that cite it, all sources at once | 1 |
| `overall` | The label is decided **in code** (word-weighted; 60% wins, otherwise mixed); the AI only writes the reason | 1 |
| `recommendations` | 2 to 5 of each kind, every item linked to sections and sources; anything not linked to the report is dropped | 1 (2 if no takeaway is left) |
| `finalize` | Adds the report's hash and version, the model that answered, the time and the warnings | none |

**State** (`AnalysisState`): `report`, `views` (the plain sections), `section_results` (appended by the parallel section steps, so their
order does not matter), `sources`, `overall`, `recommendations`, `analysis` (the finished result).

**Around the graph.** `POST /api/analysis/{report_id}` starts it in a background thread (`jobs.py`: one run per report at a time) and
returns at once; `GET` returns `running`, `done` or `failed`, the analysis, and `stale`. Results are saved in
`data/analysis/<report_id>.json` (`store.py`, atomic writes). `stale` is true when the report's sections changed after the analysis
(sha256 of every section id and text). A fresh analysis is added to the report downloads; a stale one is left out.

**Design decisions**

| Decision | Why | Trade-off |
| --- | --- | --- |
| **A separate graph**, not a step of the research graph | It runs again on any finished or edited report without searching the web; it is tested and evaluated alone; a failure here never touches a report; report writing stays as fast as before | One more graph and API to maintain; the user starts it with a button |
| Runs only when asked, in the background | Writing a report and chatting never wait for it; the free AI quota is spent only when someone wants an analysis | The first view of a report has no analysis yet |
| "Never invent" enforced in code, after the AI | Every label's evidence and every recommendation must point to real sections and sources; others are dropped, never shown | Some useful but unlinked suggestions are lost |
| The overall label decided in code | The same sections always give the same overall label; the AI cannot overrule it | Less nuance than a free AI verdict |
| Fail soft per step, and one warning when the AI is down | A failed step gives "not enough text" and a warning; the rest still runs; with no AI at all the run is "failed" and an earlier good analysis is kept | A partial analysis can be shown (with its warnings) |

About 8 AI calls and 15 to 50 seconds for a normal report (measured on two real reports, `scripts/analysis_smoke.py`).

## Evaluation (Module 4)

Code: `eval/` (no route: scripts run it), results and method in `docs/EVALUATION_REPORT.md`, the run log in `eval/runs_log.md`.
It proves how good the system is on a fixed test set, and compares two versions: v1, the research agent without its self-check, and
v2, with it.

```mermaid
graph TD
    TOPICS[30 topics + aspects<br/>eval/topics.json] --> FREEZE[Freeze one report per topic<br/>scripts/freeze_topic_reports.py]
    FREEZE --> FROZEN[(Frozen reports<br/>eval/fixtures/topic_reports)]
    FREEZE --> PAGES[(Saved pages and searches<br/>eval/cache/research)]
    FROZEN --> QA[90 questions with answers<br/>eval/qa_set.json]
    RUNNER[Runner, per topic and version<br/>eval/run_eval.py] --> RESEARCH[Research agent v1 or v2<br/>reads only the saved pages]
    PAGES --> RESEARCH
    RESEARCH --> RM[Report metrics<br/>citations, hallucination, coverage, structure, diversity]
    RESEARCH --> CM[Chat metrics<br/>the real report chat + QA]
    QA --> CM
    RESEARCH --> SM[System metrics<br/>time, calls, tokens, searches]
    RM --> FILE[(Run file, saved after every topic<br/>eval/results/runs)]
    CM --> FILE
    SM --> FILE
    FILE --> COMPARE[compare_runs.py + make_eval_charts.py<br/>v1 against v2]
    JUDGE[AI judge with a cache<br/>eval/judge.py] --- RM
    JUDGE --- CM
```

| Part | Code | What it does |
| --- | --- | --- |
| Results format | `eval/results.py` | One file per run; every metric is a number or null, and a null always carries its reason |
| Judge | `eval/judge.py`, prompts in `eval/prompts.py` | One way to ask the AI to grade: validated JSON, one retry, answers cached by prompt, prompt version and model; the call cap or the AI being down stops a run cleanly so it can resume |
| Citation validity | `eval/metrics/citations.py`, `eval/pages.py` | Link works (the app's own link checker) and the cited page supports the sentence; the judge sees each page once with all its sentences, and for a long page the parts that match them |
| Hallucination rate | `eval/metrics/grounding.py` | Claims none of whose pages supports them, from the same verdicts (no extra calls) |
| Coverage, structure | `eval/metrics/structure.py` | Aspects covered; a fixed 1 to 5 rubric for order, clarity, repetition and focus |
| Chat quality | `eval/metrics/chatbot_metrics.py`, `eval/chat_eval.py` | Faithfulness, answer relevancy, context precision and recall (RAGAS definitions) on the real chat's answers; refusal recall and wrong refusals |
| Judge check | `scripts/judge_sample.py` | 20 judge decisions for a person to confirm; at least 80% agreement before the numbers are trusted |

**Design decisions**

| Decision | Why | Trade-off |
| --- | --- | --- |
| **Frozen reports and saved pages** | Chat scores do not move when the research agent changes, and v1 and v2 read the same web, so the comparison measures the self-check, not a changed internet | A page that changed after the freeze is judged as it was |
| **LLM as judge, checked by a person** | Hundreds of citations cannot be checked by hand; the hand check of 20 decisions tells how far to trust it | The judge is an AI of the same family as the writer |
| **Cache every judge answer** | Re-runs are free, free-tier quotas last, and a changed prompt (new version) is never answered from an old cache | Disk space in `eval/cache/` (git-ignored) |
| **One judge call per cited page**, not per sentence | About 15 calls per report instead of about 40 | A very long page is shown in parts (the parts matching the sentences) |
| **RAGAS definitions through our judge by default**; the RAGAS library as an option | One cached call per question instead of about 8 uncached ones | The library is kept for cross-checks (`--backend ragas`, optional `eval` extra) |
| **Resumable runs, stop on limits** | Free tiers run out mid-run; a run saves after every topic and resumes; a limit stops it instead of filling it with nulls | A full comparison takes about two days on free quotas |
| **Evaluation only reads the app** | Its findings go to the owners; the app never changes because of an evaluation run. Example: the writer model's working notes found in report text (`(source_ids: ["P25"])`, `【P8】`) were fixed afterwards in the research agent | Fixes need a separate step |

## Where data lives

| What | Where |
| --- | --- |
| Runs and events | `data/research_runs.sqlite` (research runner) |
| Graph checkpoints (resume after restart) | `data/research_checkpoints.sqlite` |
| Web page cache | `data/research_cache/` |
| Chatbot sessions, vectors, saved reports, sample documents | `data/chatbot/` (`CHATBOT_DATA_DIR`) |
| Accounts and who owns which report or chat | `data/accounts.sqlite` |
| Saved analyses | `data/analysis/` (`ANALYSIS_DIR`) |
| Evaluation: frozen reports, questions, run files | `eval/fixtures/topic_reports/`, `eval/qa_set.json`, `eval/results/runs/` (in git) |
| Evaluation caches: judge answers, link checks, saved pages | `eval/cache/` (git-ignored) |

## Safety and errors

Every API error is `{"detail": {"code": "E_...", "message": "<plain English>"}}`. No traceback, exception name, prompt or key reaches a
response; the details are logged under a short ref that the message also carries. Pages are fetched with address checks (`app/tools/netsafe.py`:
no private networks, no redirects into them). Page text and report text are treated as data, never as instructions (the chatbot flags
instruction-like text in chunks and its guardrails block injection attempts). An optional `API_KEY` protects all routes.
