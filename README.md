# ResearchPilot

A multi-agent research assistant. Give it a topic and it plans an outline, searches the web, reads the sources and
writes a report where every claim is cited. You approve the outline before writing starts and can ask for changes to
single sections afterwards. It also gives a sentiment analysis with recommendations, lets you chat with the report,
and comes with an evaluation setup that scores all of this.

Built with LangGraph, LangChain, FastAPI, Streamlit, Chroma and LangSmith.

## 1. Install the tools

Install [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 and all dependencies for you):

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

## 2. Set up the project

```powershell
git clone <repo-url>
cd researchpilot
uv sync
copy .env.example .env
```

Then fill in `.env`:

| Variable | Where to get it |
|---|---|
| `GROQ_API_KEY` | <https://console.groq.com/keys> |
| `GEMINI_API_KEY` | <https://aistudio.google.com/apikey> |
| `LANGSMITH_API_KEY` | <https://smith.langchain.com> (Settings, API Keys) |
| `TAVILY_API_KEY` | <https://app.tavily.com> (optional, but recommended: free search engines often rate-limit, and Tavily then takes over) |
| `READER_CONTACT` | Optional: an email or project URL the page reader sends so sites know who reads them. Wikipedia blocks readers without one. |

`LLM_PROVIDER` and `SEARCH_PROVIDER` switch providers without code changes. Embeddings run locally and need no key.

## 3. Run

```powershell
uv run uvicorn app.api.main:app      # API at http://localhost:8000 (docs at /docs)
uv run streamlit run ui/streamlit_app.py      # UI at http://localhost:8501 (UI_USE_MOCK=1 = fake data, no API)
uv run pytest                                 # tests (add --cov to see coverage; the gate is 90%)
uv run ruff check .                           # lint
```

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
| `ui/` | Streamlit screens | T10, T15, T25 |
| `eval/` | Test topics, Q&A set, metrics, evaluation runs | T05, T22, T26, T29 |
| `docs/` | One document per stage (index: `docs/README.md`), architecture, API reference, evaluation report | T29, T30 |
| `tests/` | Tests | all |
| `data/` | Local Chroma DB and checkpoints (not committed) | |

Each placeholder file names its task ID and owner. The full task list is in the project tracker sheet.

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
