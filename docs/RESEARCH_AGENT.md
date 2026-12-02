# Research agent (Module 1)

Topic in, cited report out. The agent checks the topic, plans an outline, **waits for a person to approve it**,
researches every section on the web in parallel, writes each section only from pages it really read, numbers the
citations, optionally checks itself, and hands the report to the chatbot. Later the person can ask for changes that
redo **only the affected sections**.

Code: `app/agents/research/` (the graph and its helpers) and `app/agents/research/nodes/` (one file per step), with
the web tools in `app/tools/` and the shared AI layer in `app/llm/`. Tests: `tests/research/`. The task list it was
built from is `docs/tasks/RESEARCH_AGENT_TASKS.md` (RA1 to RA19); how the build differs from that spec is in
`docs/RESEARCH_AGENT_AUDIT.md`; speed and reliability measurements are in `docs/SPEED_RELIABILITY.md`.

## The flow

One resumable LangGraph (`graph.py`):

```
START -> triage --(ok)--> planner -> outline_gate --(approved)--> dispatch
            |                 ^            |
            |                 +--(revise)--+
            +--(vague | unsafe | invalid)--> END (the person is told why)

dispatch --one Send per section--> section_worker x N   (queries -> search -> read pages -> passages -> write)
section_worker (all done) -> compile --(verify on)--> verify -> finalize -> END
                                    --(verify off)----------> finalize -> END

later: change text -> change -> change_confirm (pause) -> change_apply -> dispatch (affected sections only) -> ...
```

| Step | File | What it does |
| --- | --- | --- |
| Triage | `nodes/triage.py` | Cheap checks in code (length 3 to 300 characters, letters, not a bare link), then one cheap AI call: is the topic a focused, web-researchable report? Ends with `needs_clarification`, `refused` or `invalid` otherwise. |
| Planner | `nodes/planner.py` | Writes the outline: a title, and per section a title, a one-sentence goal and 2 to 4 subtopics (3 to 8 sections, 5 by default). Validated in code. |
| Outline gate | `nodes/outline_gate.py` | **Pause 1 (human in the loop).** The person approves, edits, asks for a revision with a note (at most 3), or cancels. |
| Prefetch | `prefetch.py` | While the person reads the outline, the first search round already runs, so research starts warm. |
| Section worker | `nodes/section.py` | Per section, in parallel (3 at a time): search queries, web search, page reading, cutting pages into passages, reranking passages against the section goal, a second search round if the section is thin. |
| Source registry | `registry.py` | A page gets a source number **only if it was really fetched and gave usable passages**. The writer can cite nothing else, so sources cannot be invented. |
| Writer | `nodes/writer.py` | Writes the section from its passages. **"No citation, no claim" is enforced in code:** a sentence without a valid citation is removed, and the model's working notes (`(source_ids: ...)`, `【P8】`, "according to S15") are stripped (`text.py`). |
| Dedupe | `nodes/dedupe.py` | The same fact in two sections is kept once. |
| Compile | `nodes/compile.py` | Builds the report in the frozen format: numeric `[n]` citations, sources 1 to N, fixed texts for empty sections. |
| Verify | `nodes/verify.py` | The optional self-check (`verify_enabled`, on by default): link check, a free number check, one AI check per section (yes, partial, no), re-cite or drop unsupported claims, and one rewrite of a section that loses over 40% of its claims. |
| Finalize | `graph.py` | Sets the status and version and, when `RA_KB_MODE` is `inprocess` or `http`, delivers the whole report to the chatbot's knowledge base (`POST /api/research/{run_id}/kb` does it by hand). |
| Change | `nodes/change.py` | **Pause 2.** A plain-text change ("add a section on policy", "make section 3 longer", "replace the weak sources in section 2") is turned into a plan; the person confirms it; only those sections are redone. Every other section keeps its exact text. Each change makes a new report version. |

## Human in the loop and checkpoints

- **Outline approval** (`POST /api/research/{run_id}/outline` with `approve`, `revise` plus a note, an edited
  `outline`, or `cancel`).
- **Change confirmation** (`POST .../changes`, then `POST .../changes/confirm` with `{"confirm": true}`), on by
  default (`RA_CONFIRM_CHANGES`). In the web app this is the "Ask for a change" box under the report. Vague requests ("make it better") get a question back instead of a plan.
- **Clarification** (`POST .../clarify` with a better topic) after triage said the topic was too vague.
- LangGraph saves the state after every step in SQLite (`checkpoint.py`, `data/research_checkpoints.sqlite`,
  thread id = run id), so a run waiting for a person survives a restart of the server. `POST .../resume` continues
  an interrupted run.

## Run statuses and progress events

Statuses: `queued`, `planning`, `awaiting_outline`, `researching`, `writing`, `verifying`, `completed`,
`completed_with_warnings`, `needs_clarification`, `refused`, `awaiting_change_confirmation`, `applying_changes`,
`interrupted`, `cancelled`, `failed`.

The web app follows a run with `GET /api/research/{run_id}/events` (Server-Sent Events, `events.py`): `run_started`,
`triage_done`, `outline_ready`, `outline_approved`, `section_started`, `search_done`, `page_read`, `section_written`,
`verify_started`, `verify_done`, `report_ready`, `change_plan_ready`, `change_applied`, `kb_delivered`, `warning`,
`error`, `cancelled`, `done`.

## Limits and failure handling

- **Budgets** (`budgets.py`): per run at most 150 AI calls, 40 searches, 80 page fetches and 600 seconds. Out of
  budget, the remaining sections are marked skipped and the run still ends with a report
  (`completed_with_warnings`).
- **Fail soft:** a page that fails, a section that fails, or the self-check failing never fails the run; it adds a
  warning. Cancelling keeps the sections already finished.
- **AI layer** (`app/llm/`): Gemini first, Groq as the spare. With a spare, the first model gets 20 seconds and no
  retry; a model that fails twice in 60 seconds is skipped for a while (60 seconds after a rate limit, 120 seconds
  after time-outs and overload, 600 seconds after a used-up daily quota). Calls are paced under each provider's per-minute limits.
- **Web safety** (`app/tools/`): the SSRF guard (`netsafe.py`) refuses internal and private addresses; robots.txt is
  respected; pages are capped at 2 MB and PDFs at 15 pages; social media and video sites are never used as sources;
  at most 2 pages per site per section and no site above 40% of a report's sources. Trusted sites (official,
  research, major news) rank higher; `RA_TRUSTED_DOMAINS` and `RA_LOW_QUALITY_DOMAINS` extend the lists.
- **Errors** never reach the user raw: `{"detail": {"code": "E_...", "message": "..."}}` (`errors.py`), for example
  `E_TOPIC_VAGUE`, `E_TOPIC_UNSAFE`, `E_RUN_NOT_FOUND`, `E_RUN_NOT_AWAITING`, `E_RUN_BUSY`, `E_OUTLINE_INVALID`,
  `E_CHANGE_UNCLEAR`, `E_LIMIT_REACHED`, `E_SEARCH_UNAVAILABLE`, `E_LLM_UNAVAILABLE`, `E_INTERNAL`.

## Settings

Every setting in `config.py` can be changed with an environment variable `RA_` plus its name in capitals. The ones
most often changed:

| Setting | Default | Meaning |
| --- | --- | --- |
| `RA_TARGET_SECTIONS` | 5 | Sections the planner aims for (3 to 8 allowed) |
| `RA_SECTION_WORDS` | 220 | Target words per section |
| `RA_SECTION_CONCURRENCY` | 3 | Sections researched at the same time |
| `RA_MAX_SEARCH_ROUNDS` | 2 | Search rounds per section |
| `RA_VERIFY_ENABLED` | true | The self-check (v2); the evaluation compares it on and off |
| `RA_CONFIRM_CHANGES` | true | Ask the person to confirm a change plan |
| `RA_PREFETCH_DURING_OUTLINE` | true | Start searching while the outline is read |
| `RA_MAX_LLM_CALLS` / `RA_MAX_RUN_SECONDS` | 150 / 600 | Per-run budget |
| `RA_CACHE_MODE` | readwrite | Search and page cache: `readwrite`, `readonly` (evaluation) or `off` |
| `RA_KB_MODE` | off | How finalize hands the report to the chatbot: `off`, `inprocess` or `http` |

## Try it

```bash
uv run uvicorn app.api.main:app                       # the API (the web app in web/ uses it)
curl -X POST localhost:8000/api/research -H 'Content-Type: application/json' -d '{"topic": "Millets revival in India"}'
curl localhost:8000/api/research/<run_id>             # status and outline
curl -X POST localhost:8000/api/research/<run_id>/outline -H 'Content-Type: application/json' -d '{"action": "approve"}'
curl localhost:8000/api/research/<run_id>/report      # the finished report
uv run pytest tests/research                          # offline tests, fake AI and fake web
```

How well it works (citation validity, hallucination rate, structure, the self-check on and off) is measured in
`docs/EVALUATION_REPORT.md`.
