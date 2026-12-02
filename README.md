# ResearchPilot

A multi-agent research assistant. Give it a topic and it plans an outline, searches the web, reads the sources and
writes a report where every claim is cited. You approve the outline before writing starts and can ask for changes to
single sections afterwards. It also gives a sentiment analysis with recommendations, lets you chat with the report,
and comes with an evaluation setup that scores all of this.

Built with LangGraph, LangChain, FastAPI, Chroma and LangSmith, with a Next.js web app.

## 1. Install the tools

- [uv](https://docs.astral.sh/uv/): it installs Python 3.12 and all Python dependencies for you.
- [Node.js](https://nodejs.org/) 20.9 or newer, for the web app.

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh                                    # macOS / Linux
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"  # Windows
```

## 2. Set up the project

```bash
git clone <repo-url>
cd researchpilot
uv sync
cp .env.example .env          # Windows: copy .env.example .env
cd web && npm install && cd ..
```

Then fill in `.env`:

| Variable | Where to get it |
|---|---|
| `GROQ_API_KEY` | <https://console.groq.com/keys> |
| `GEMINI_API_KEY` | <https://aistudio.google.com/apikey> |
| `LANGSMITH_API_KEY` | <https://smith.langchain.com> (Settings, API Keys) |
| `TAVILY_API_KEY` | <https://app.tavily.com> (optional, but recommended: free search engines often rate-limit, and Tavily then takes over) |
| `READER_CONTACT` | Optional: an email or project URL the page reader sends so sites know who reads them. Wikipedia blocks readers without one. |

`LLM_PROVIDER` and `SEARCH_PROVIDER` switch providers without code changes; when both AI keys are set, the other
provider is the automatic spare. Embeddings run locally and need no key. Other useful settings in `.env`:
`ACCOUNTS_REQUIRED=true` (sign-in, each user sees only their own reports), `API_KEY` (protects the API),
`LANGSMITH_TRACING=true` (traces every run in LangSmith, see section 7). Never commit `.env`.

## 3. Run

Two terminals, from the project root:

```bash
uv run uvicorn app.api.main:app          # 1. the API at http://localhost:8000 (every route: http://localhost:8000/docs)
cd web && npm run dev                    # 2. the web app at http://localhost:3000
```

Open <http://localhost:3000/app>. Then:

1. Type a topic and start. Read the proposed outline: edit, add or remove sections, ask for a revision, or approve it.
2. Watch the sections being written; each one appears as soon as it is finished.
3. Read the report: every claim has a numbered citation, and the sources are listed at the end.
4. Ask for a change ("make section 3 more detailed", "add a section on government policy"): the app shows the plan,
   you confirm it, and only those sections are rewritten. Earlier versions are kept.
5. Run the analysis (sentiment per section, per source and overall, with recommendations).
6. Chat with the report: answers cite the report's sections and sources, or say "This is not in the report".
7. Download the report as PDF, Word or Markdown.

Checks:

```bash
uv run pytest                    # 2,300+ offline tests: fake AI and fake web, no keys (add --cov for coverage)
uv run pytest -m live            # the live tests: they call the real AI with the keys in .env
uv run ruff check .              # lint
cd web && npx tsc --noEmit && npm run lint   # web app type check and lint
```

The older Streamlit UI still runs (`uv run streamlit run ui/streamlit_app.py`, port 8501), but the web app replaces it.

Do not add `--reload` while a report is being written: it restarts the server whenever a `.py` file is saved (even a test) and the running research stops (it can be resumed, but it is lost time). Use `--reload` only while editing code.

## 4. Project structure

| Folder | What lives there | Tasks |
|---|---|---|
| `app/config.py` | Settings from `.env` (`from app.config import settings`) | T01 |
| `app/llm/` | Swappable LLM provider layer | T02 |
| `app/agents/research/` | Research graph: state, planner, sources, writer, compiler, verifier, change requests | T03, T06, T07, T11, T12, T16, T17, T21 |
| `app/agents/analysis/` | Sentiment and recommendations | T18, T23 |
| `app/tools/` | Web search and page reader | T04, T08 |
| `app/kb/` | The first knowledge base (chunking, embeddings, Chroma; T09). Chat runs on `app/chatbot/` below | T09 |
| `app/chatbot/` | The report chatbot: chats tied to one report, section and source on every answer, refuses what the report does not say, guardrails, `/api/reports` | T14, T19, T20 |
| `app/api/` | FastAPI routes | T24 |
| `web/` | The web app (Next.js): landing page and the app at `/app` (`web/README.md`) | T10, T15, T25 |
| `ui/` | The first Streamlit UI (replaced by `web/`) | T10, T15, T25 |
| `eval/` | Test topics, frozen reports, Q&A set, the AI judge, metrics, the v1/v2 runner, results | T05, T22, T26, T29 |
| `docs/` | One document per stage (index: `docs/README.md`), architecture, API reference, evaluation report | T29, T30 |
| `tests/` | Tests | all |
| `data/` | Local Chroma DB and checkpoints (not committed) | |

The documentation has one document per stage; start at `docs/README.md`.

## 5. Git workflow

- Never push to `main` directly. Every change goes through a pull request.
- Branch name: task ID plus a short name, for example `feature/T04-search-tool`.
- Commit messages start with the task ID, for example `T04: add ddgs search tool`.
- Assign the reviewer listed for that task in the tracker sheet. After the merge, update the task's status in the sheet.
- Run `uv run pytest` and `uv run ruff check .` before opening a pull request.
- Never commit `.env` or API keys.

## 6. Chatting with a report

A finished report is saved into the chatbot's knowledge base automatically (`RA_KB_MODE=inprocess` in `.env`), or by hand:
`PUT /api/reports/{report_id}` with the exported report JSON. Then:

```text
POST /api/sessions                      {"report_id": "<id>"}      create a chat about that report
POST /api/sessions/{id}/messages        {"content": "..."}         ask; the answer lists its sources (section and links)
POST /api/sessions/{id}/messages/stream                           the same, streamed
GET  /api/reports                                                  saved reports and their status
```

A question the report cannot answer gets the fixed reply "This is not in the report." (needs `GRAPH_ROUTER=true`).
Real-services check without any AI calls: `uv run python scripts/integration_smoke.py`.
New here? Start with `docs/EASY_GUIDE.md` (the whole flow in plain words, with analogies).
How the chat works, endpoints, error codes, settings, tuning and latency numbers: `docs/REPORT_CHAT.md`.
Evaluate it: `uv run python scripts/eval_report_chat.py` (add `--real-llm` once keys are in `.env`). Where this came from and every decision: `docs/INTEGRATION.md`. Task lists: `docs/tasks/`.

## 7. Evaluation and tracing

```bash
uv run python -m eval.run_eval --version v2 --topics t01,t04 --run-name my-run   # report, chat and system metrics (real AI)
uv run python -m eval.run_eval --version v2 --topics t01 --run-name plumbing --fake   # stand-ins: free, no keys
uv run python scripts/compare_runs.py v1-final v2-final                          # compare two versions
uv run python scripts/eval_report_chat.py                                        # the 346-question chat exam (stand-in)
```

Results, method and the v1 against v2 comparison: `docs/EVALUATION_REPORT.md`. For LangSmith, set
`LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY` in `.env`, restart the API, and every research run, analysis and chat
answer appears in the `researchpilot` project at <https://smith.langchain.com>.
