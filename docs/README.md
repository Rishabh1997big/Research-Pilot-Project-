# ResearchPilot documentation

Topic in, cited report out: **research agent** (topic -> outline approved by a person -> cited report), **analysis
agent** (sentiment and recommendations), **report chatbot** (questions about one report, with citations, or "not in
the report"), and the **evaluation** that measures all of it. Setup and start commands are in the main `README.md`.

## Start here

| Read | When |
| --- | --- |
| `EASY_GUIDE.md` | First: the whole flow in plain words, with analogies |
| `architecture.md` | How the parts fit together: graphs, state, data, decisions |
| `API.md` | Every route, request body and error code |

## One document per stage

| Stage | Document | Code |
| --- | --- | --- |
| 1. Research agent | `RESEARCH_AGENT.md`: the flow, human approval, change requests, limits, settings | `app/agents/research/`, `app/tools/` |
| 2. Analysis agent | `ANALYSIS.md`: labels, fields, how it runs, the API and the web panel | `app/agents/analysis/` |
| 3. Report chatbot | `REPORT_CHAT.md`: retrieval, refusals, citations, settings, tuning and latency | `app/chatbot/` |
| 4. Evaluation | `EVALUATION_REPORT.md`: test set, metrics, v1 against v2 results, failures, limits; tables in `eval_comparison.md`, charts in `eval_charts/` | `eval/` |
| Downloads | `DOWNLOADS.md`: the report as PDF, Word or Markdown | `app/export/` |
| Accounts | `ACCOUNTS.md`: sign-up, sign-in and who can see what | `app/auth/`, `app/api/auth.py` |
| Web app | `web/README.md` | `web/` |

## Background and history

| Document | What it is |
| --- | --- |
| `INTEGRATION.md` | How the research agent and the chatbot were combined into one project, and the open points |
| `RESEARCH_AGENT_AUDIT.md` | How the research agent's build differs from its task list |
| `SPEED_RELIABILITY.md` | Measured speed and reliability of real research runs, and what was changed for them |
| `tasks/` | The three task lists the project was built from (research agent, chatbot, analysis and evaluation) |

The evaluation's own working files (run log, judge check, sentiment labelling) live next to its code in `eval/`.
