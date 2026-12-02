# API reference

One FastAPI app, `app/api/main.py`, started with `uv run uvicorn app.api.main:app` (port 8000). The web app in `web/`
uses only these routes. The live, clickable version of this list is at `http://localhost:8000/docs`.

## Rules for every route

- **Errors** always have one shape, never a stack trace: `{"detail": {"code": "E_...", "message": "plain English"}}`.
  Status codes: invalid input 422, unknown id 404, wrong state or busy 409, limits 429, anything unexpected 500.
- **API key (optional):** when `API_KEY` is set, research and chat routes need the header `X-API-Key` (401
  `E_UNAUTHORIZED` otherwise).
- **Accounts (optional):** with `ACCOUNTS_REQUIRED=true`, runs, reports, chats and analyses belong to the account that
  made them; anyone else gets the same 404 as for an id that does not exist (`app/api/access.py`). Sign-in uses an
  HttpOnly cookie (`docs/ACCOUNTS.md`).
- **Long work never blocks a request:** research and analysis answer 202 at once and run in the background.

## Research (Module 1) `/api/research`

| Method and path | Body | What it does |
| --- | --- | --- |
| `POST /api/research` | `{"topic": "...", "options": {}}` | Starts a run (202, returns `run_id`). |
| `GET /api/research` | | Your runs, newest first. |
| `GET /api/research/{run_id}` | | Status, outline, what it is waiting for, progress. |
| `GET /api/research/{run_id}/events` | | Live progress as Server-Sent Events (see `docs/RESEARCH_AGENT.md`). |
| `POST /api/research/{run_id}/outline` | `{"action": "approve" \| "revise" \| "cancel", "outline": [...], "note": "..."}` | Answers the outline pause: approve (optionally with an edited outline), ask for a revision with a note, or cancel. |
| `POST /api/research/{run_id}/clarify` | `{"topic": "..."}` | A clearer topic after triage asked for one. |
| `POST /api/research/{run_id}/changes` | `{"text": "add a section on policy"}` | A change request on a finished report; returns the plan. |
| `POST /api/research/{run_id}/changes/confirm` | `{"confirm": true}` | Confirms (or drops) the change plan; only the affected sections are redone. |
| `POST /api/research/{run_id}/cancel` | | Stops the run; finished sections are kept. |
| `POST /api/research/{run_id}/resume` | | Continues an interrupted run from its checkpoint. |
| `GET /api/research/{run_id}/report` | | The report JSON (frozen format: `[n]` citations, sources 1 to N). |
| `GET /api/research/{run_id}/report/versions` | | Every version of the report (one per change). |
| `GET /api/research/{run_id}/report/download?format=pdf\|docx\|md` | | The report as a file, with its analysis when an up-to-date one exists (`docs/DOWNLOADS.md`). |
| `POST /api/research/{run_id}/kb` | | Sends the report to the chatbot's knowledge base again (normally automatic). |

## Analysis (Module 2) `/api/analysis`

| Method and path | What it does |
| --- | --- |
| `POST /api/analysis/{report_id}` | Starts the sentiment and recommendations analysis of a finished report (202; 409 `E_ANALYSIS_RUNNING` if one is running, 409 `E_REPORT_NOT_READY` if the report is still being written). |
| `GET /api/analysis/{report_id}` | The saved analysis, with `status` (running, done, failed) and `stale` (the report changed since); 404 `E_ANALYSIS_NOT_FOUND` if never analysed. |

Fields and labels: `docs/ANALYSIS.md`.

## Chat (Module 3)

| Method and path | Body | What it does |
| --- | --- | --- |
| `POST /api/sessions` | `{"title": "...", "report_id": "..."}` | A new chat. With `report_id` it answers only from that report (report mode); without, it is an ordinary chat. |
| `GET /api/sessions` | | Your chats. |
| `GET /api/sessions/{session_id}` | | One chat with its messages. |
| `PATCH /api/sessions/{session_id}` | `{"title": "..."}` | Renames a chat. |
| `DELETE /api/sessions/{session_id}` | | Deletes a chat. |
| `POST /api/sessions/{session_id}/messages` | `{"content": "..."}` (1 to 8,000 characters) | Asks a question; returns the answer with `[n]` citations, or "This is not in the report". |
| `POST /api/sessions/{session_id}/messages/stream` | `{"content": "..."}` | The same answer, streamed as Server-Sent Events. |
| `GET /api/sessions/{session_id}/approvals` | | Answers waiting for a person to approve a tool (ordinary chats only). |
| `POST /api/sessions/{session_id}/approvals/{approval_id}` | `{"approved": true}` | Approves or denies that tool call. |
| `GET /api/reports` | | Reports in the chatbot's knowledge base. |
| `GET /api/reports/{report_id}` | | One stored report. |
| `PUT /api/reports/{report_id}` | the report JSON | Stores (or replaces) a whole report. |
| `PUT /api/reports/{report_id}/sections/{section_id}` | one section | Replaces one section and re-embeds only it. |
| `DELETE /api/reports/{report_id}` | | Removes a report from the knowledge base. |
| `GET /api/documents`, `POST /api/documents` | a file upload | Company documents for ordinary chats (PDF, Word, text). |

How the chatbot answers: `docs/REPORT_CHAT.md`.

## Accounts `/api/auth`, `/api/account`

| Method and path | Body | What it does |
| --- | --- | --- |
| `GET /api/auth/config` | | Whether accounts are switched on (the web app shows sign-in only then). |
| `POST /api/auth/signup` | `{"username": "...", "password": "..."}` | Creates an account and signs in. |
| `POST /api/auth/signin` | `{"username": "...", "password": "...", "remember": false}` | Signs in (cookie). |
| `POST /api/auth/signout`, `POST /api/auth/signout-all` | | Signs out here, or on every device. |
| `GET /api/auth/me` | | The signed-in user. |
| `POST /api/auth/change-password` | `{"current_password": "...", "new_password": "..."}` | Changes the password. |
| `GET /api/account/library` | | Your reports with their chats. |
| `DELETE /api/account` | `{"password": "..."}` | Deletes the account and everything it owns (password required). |

## Health

| Method and path | What it does |
| --- | --- |
| `GET /health` | The server is up. |
| `GET /health/ai` | Which AI services are set up, and which models are being skipped right now after errors or a used-up quota. |
