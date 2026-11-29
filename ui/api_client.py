"""The only place the UI talks to the backend.

Real mode (the default) calls the one API (`uvicorn app.api.main:app`): the research routes under `/api/research`
and the chatbot routes under `/api/sessions` and `/api/reports`. Set `UI_USE_MOCK=1` to use fake data in the same
shapes, so the screens can be tried and tested without the API.

Outline shape used by the screens (`id` is None for a section the user just added):
    {"id": "s1" | None, "title": "...", "goal": "...", "subtopics": ["...", ...]}
The API calls the id `section_id`; the two helpers below convert.

Every failure becomes `ApiError` with a message that is safe to show: no URL, exception name or traceback.
"""

from __future__ import annotations

import os
import time
from typing import Any

import httpx

from app.agents.research.schemas import MAX_SUBTOPICS, MAX_TITLE_CHARS, MIN_SUBTOPICS
from app.config import settings

TIMEOUT = 60  # one request; the research itself runs in the background
PLAN_TIMEOUT = 300  # how long to wait for the outline after a topic is sent
POLL_S = 1.0  # how often the UI asks for the state of a run
REJECT_WINDOW_S = 3.0  # after "approve": how long to watch for the API sending the outline back with problems
MOCK_DELAY = 0.3  # seconds; long enough to see the spinner, short enough to keep clicks and tests quick
MIN_SECTIONS, MAX_SECTIONS = 3, 8  # the research agent's defaults (RA_MIN_SECTIONS / RA_MAX_SECTIONS)

ENDED = {"completed", "completed_with_warnings", "failed", "cancelled", "refused", "needs_clarification"}
FINISHED = {"completed", "completed_with_warnings"}
# The server restarted while the run was working. Its progress is saved: POST /resume continues it. This status is not
# in ENDED (the run can go on), and before it was handled the writing screen polled forever with no message.
INTERRUPTED = "interrupted"
INTERRUPTED_MESSAGE = (
    "The server restarted while this report was being written. Your progress is saved: press Resume to continue."
)
SERVER_DOWN = "The server is not reachable. Start it with: uv run uvicorn app.api.main:app"


class ApiError(Exception):
    """The API could not be reached or returned an error. The message is safe to show to the user."""

    def __init__(self, message: str, code: str | None = None, suggestions: list[str] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.suggestions = suggestions or []  # narrower topics to offer when a topic was too vague or too broad


class OutlineRejected(ApiError):
    """The outline cannot be approved as it is; `problems` says what to change."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__(" ".join(problems) or "The outline cannot be approved as it is.", "E_OUTLINE_INVALID")
        self.problems = problems


def use_mock() -> bool:
    return os.getenv("UI_USE_MOCK", "0") == "1"


# ---------- shapes ----------


def to_ui_section(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": item.get("section_id"),
        "title": item.get("title", ""),
        "goal": item.get("goal", ""),
        "subtopics": list(item.get("subtopics") or []),
    }


def to_api_section(section: dict[str, Any]) -> dict[str, Any]:
    item = {"title": section["title"], "goal": section.get("goal", ""), "subtopics": section["subtopics"]}
    return {"section_id": section["id"], **item} if section.get("id") else item


def outline_problems(sections: list[dict[str, Any]]) -> list[str]:
    """What is wrong with an outline, in plain words (the API's rules), so the user sees it before sending."""
    problems: list[str] = []
    if len(sections) < MIN_SECTIONS:
        problems.append(f"The outline needs at least {MIN_SECTIONS} sections; it has {len(sections)}.")
    if len(sections) > MAX_SECTIONS:
        problems.append(f"The outline can have at most {MAX_SECTIONS} sections; it has {len(sections)}.")
    seen: set[str] = set()
    for number, section in enumerate(sections, start=1):
        title = " ".join(section["title"].split())
        if len(title) > MAX_TITLE_CHARS:
            problems.append(f"Section {number}'s title is longer than {MAX_TITLE_CHARS} characters.")
        if title.lower() in seen:
            problems.append(f"Two sections are called '{title}'; give each its own title.")
        seen.add(title.lower())
        if not section.get("goal", "").strip():
            problems.append(f"Section {number} ({title}) needs a goal: what it must answer.")
        if not MIN_SUBTOPICS <= len(section["subtopics"]) <= MAX_SUBTOPICS:
            problems.append(f"Section {number} ({title}) needs {MIN_SUBTOPICS} to {MAX_SUBTOPICS} subtopics.")
    return problems


# ---------- real API ----------

_client: httpx.Client | None = None  # tests put a TestClient here


def _http() -> httpx.Client:
    global _client
    if _client is None:
        headers = {"X-API-Key": key} if (key := os.getenv("API_KEY", "").strip()) else {}
        _client = httpx.Client(base_url=settings.api_base_url, timeout=TIMEOUT, headers=headers)
    return _client


def _message_of(response: httpx.Response) -> tuple[str, str | None]:
    try:
        detail = response.json().get("detail")
        if isinstance(detail, dict) and detail.get("message"):
            return str(detail["message"]), detail.get("code")
        if isinstance(detail, list):  # a request the API could not read
            return "The request was not accepted. Please check what you entered.", "E_INVALID_INPUT"
    except (ValueError, AttributeError):
        pass
    return f"The server could not do that (HTTP {response.status_code}). Please try again.", None


def _request(method: str, path: str, **kwargs: Any) -> Any:
    try:
        response = _http().request(method, path, **kwargs)
    except httpx.HTTPError:
        raise ApiError(SERVER_DOWN, "E_UNREACHABLE") from None
    if response.status_code >= 400:
        message, code = _message_of(response)
        raise ApiError(message, code)
    try:
        return response.json() if response.content else {}
    except ValueError:
        raise ApiError("The server sent an answer the app could not read.") from None


def health() -> dict[str, Any] | None:
    """The API's /health answer, or None when it is down (never raises; gives up quickly)."""
    try:
        response = _http().get("/health", timeout=1)
        response.raise_for_status()
        return response.json()  # type: ignore[no-any-return]
    except (httpx.HTTPError, ValueError):
        return None


def _suggestions_of(status: dict[str, Any]) -> list[str]:
    pending = status.get("pending") or {}
    return [str(s) for s in pending.get("suggestions", []) if str(s).strip()][:3]


def _problem_with(status: dict[str, Any]) -> str:
    if status["status"] == "needs_clarification":
        return "This topic is too broad or unclear to research well. Pick a narrower one below, or reword it."
    if status.get("error"):
        return str(status["error"].get("message") or "The research could not be completed.")
    if status["status"] == "cancelled":
        return "The research was cancelled."
    return "The research could not be completed. Please try again."


def _wait_for(run_id: str, targets: set[str], timeout: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while True:
        status = _request("GET", f"/api/research/{run_id}")
        if status["status"] in targets or status["status"] in ENDED or status["status"] == INTERRUPTED:
            return status  # type: ignore[no-any-return]
        if time.monotonic() >= deadline:
            raise ApiError("This is taking longer than expected. Please try again in a moment.", "E_TIMEOUT")
        time.sleep(POLL_S)


def start_research(topic: str) -> dict[str, Any]:
    """Send a topic and wait for the planned outline. Returns {"run_id": str, "sections": [outline sections]}.

    The research then waits for the outline to be approved (human-in-the-loop)."""
    if use_mock():
        time.sleep(MOCK_DELAY)
        if topic.strip().lower() in MOCK_BROAD_TOPICS:  # lets the "too broad" screen be tried without the API
            raise ApiError(
                "This topic is too broad or unclear to research well. Pick a narrower one below, or reword it.",
                "E_TOPIC_VAGUE",
                [
                    "AI in healthcare diagnostics",
                    "AI regulation in the European Union",
                    "AI coding assistants adoption",
                ],
            )
        return {"run_id": "mock-run-1", "sections": [dict(s) for s in MOCK_OUTLINE]}
    started = _request("POST", "/api/research", json={"topic": topic})
    status = _wait_for(started["run_id"], {"awaiting_outline"}, PLAN_TIMEOUT)
    if status["status"] == INTERRUPTED:
        raise ApiError("The server restarted while planning. Please start the research again.", "E_INTERRUPTED")
    if status["status"] != "awaiting_outline":
        raise ApiError(_problem_with(status), (status.get("error") or {}).get("code"), _suggestions_of(status))
    return {"run_id": status["run_id"], "sections": [to_ui_section(i) for i in status.get("outline") or []]}


def approve_outline(run_id: str, sections: list[dict[str, Any]]) -> dict[str, Any]:
    """Send the approved (possibly edited) outline; writing starts. Returns {"status": "writing"}.

    Raises OutlineRejected when the outline is not acceptable (checked here first, then by the API)."""
    if problems := outline_problems(sections):
        raise OutlineRejected(problems)
    if use_mock():
        time.sleep(MOCK_DELAY)
        return {"status": "writing"}
    body = {"action": "approve", "outline": [to_api_section(s) for s in sections]}
    _request("POST", f"/api/research/{run_id}/outline", json=body)
    deadline = time.monotonic() + REJECT_WINDOW_S
    while time.monotonic() < deadline:  # an outline the API rejects comes back as "awaiting_outline" with errors
        status = _request("GET", f"/api/research/{run_id}")
        errors = (status.get("pending") or {}).get("errors") or []
        if status["status"] == "awaiting_outline" and errors:
            raise OutlineRejected([str(e) for e in errors])
        if status["status"] != "researching":
            break
        time.sleep(0.2)
    return {"status": "writing"}


def get_progress(run_id: str) -> dict[str, Any]:
    """{"status", "done", "total", "warnings", "problem", "interrupted"} for a run; `problem` says why when it ended
    badly; `interrupted` is True when a server restart stopped it (resume_research() continues it)."""
    if use_mock():
        _MOCK_POLLS[run_id] = _MOCK_POLLS.get(run_id, 0) + 1
        done = min(_MOCK_POLLS[run_id] - 1, len(MOCK_OUTLINE))
        status = "completed" if done >= len(MOCK_OUTLINE) else "researching"
        ready = [{"section_id": f"s{i + 1}", "title": item["title"], "status": "written",
                  "preview": f"Draft text of {item['title']}."} for i, item in enumerate(MOCK_OUTLINE[:done])]
        return {"status": status, "done": done, "total": len(MOCK_OUTLINE), "warnings": [], "problem": None,
                "interrupted": False, "ready": ready}  # fmt: skip
    status = _request("GET", f"/api/research/{run_id}")
    progress = status.get("progress") or {}
    ended_badly = status["status"] in ENDED - FINISHED
    return {
        "status": status["status"],
        "done": progress.get("sections_done", 0),
        "total": progress.get("sections_total", 0),
        "warnings": status.get("warnings", []),
        "problem": _problem_with(status) if ended_badly else None,
        "interrupted": status["status"] == INTERRUPTED,
        # sections written so far, with their draft text (shown on the writing screen as they finish)
        "ready": list(status.get("sections_ready") or []),
    }


def resume_research(run_id: str) -> None:
    """Continue a run that a server restart interrupted, from its last saved step."""
    if use_mock():
        return
    _request("POST", f"/api/research/{run_id}/resume")


def get_report(run_id: str) -> dict[str, Any]:
    """The finished report in the shared report format (sections, sources, warnings)."""
    if use_mock():
        return dict(MOCK_REPORT)
    return _request("GET", f"/api/research/{run_id}/report")  # type: ignore[no-any-return]


def open_chat(run_id: str, report: dict[str, Any]) -> str:
    """Start a chat about this report and return its session id. Makes sure the chatbot has the report first."""
    if use_mock():
        return "mock-session-1"
    try:
        _request("GET", f"/api/reports/{report['report_id']}")
    except ApiError as exc:
        if exc.code != "E_REPORT_NOT_FOUND":
            raise
        _request("POST", f"/api/research/{run_id}/kb")  # the report was never delivered (or delivery failed): do it now
    title = str(report.get("title", "Report chat"))[:80]
    session = _request("POST", "/api/sessions", json={"title": title, "report_id": report["report_id"]})
    return str(session["id"])


def ask(session_id: str, question: str) -> dict[str, Any]:
    """Ask a question in a report chat. Returns {"answer": str, "sources": [{"number","section","urls"}],
    "citations": [{"number","title","url"}]} (citations: the report's [n] in the answer)."""
    if use_mock():
        time.sleep(MOCK_DELAY)
        source = {"number": 1, "section": "Section 1: Market overview", "urls": ["https://example.com/market"]}
        answer = f"(mock) The report covers this in its market overview. [E1] You asked: {question}"
        return {"answer": answer, "sources": [source]}
    turn = _request("POST", f"/api/sessions/{session_id}/messages", json={"content": question})
    message = turn["assistant_message"]
    return {
        "answer": message["content"],
        "sources": [
            {"number": s.get("number"), "section": s.get("section", ""), "urls": s.get("urls", [])}
            for s in message.get("sources", [])
        ],
        # C1: the report's own source numbers used in the answer as [n], with title and link (empty for older answers)
        "citations": [
            {"number": c["number"], "title": c.get("title", ""), "url": c.get("url", "")}
            for c in message.get("citations", [])
        ],
    }


# ---------- mock data ----------

_MOCK_POLLS: dict[str, int] = {}
MOCK_BROAD_TOPICS = {"ai", "technology", "science"}
MOCK_OUTLINE = [
    {"id": "s1", "title": "Market overview", "goal": "How big the market is and how fast it grows",
     "subtopics": ["sales volume", "growth rate"]},
    {"id": "s2", "title": "Key players", "goal": "Who leads the market and who is entering",
     "subtopics": ["market share", "new entrants"]},
    {"id": "s3", "title": "Government policy", "goal": "Which policies shape demand",
     "subtopics": ["subsidies", "regulation"]},
    {"id": "s4", "title": "Challenges and outlook", "goal": "What could slow growth and the forecast",
     "subtopics": ["risks", "forecast"]},
]  # fmt: skip
MOCK_REPORT: dict[str, Any] = {
    "report_id": "mock-report-1",
    "title": "Mock report: electric two-wheelers",
    "topic": "Electric two-wheelers",
    "version": 1,
    "status": "completed",
    "sections": [
        {"section_id": s["id"], "index": i, "title": s["title"], "status": "written", "warnings": [],
         "text": f"{s['goal']}. The market grew strongly in 2025 [1]."}
        for i, s in enumerate(MOCK_OUTLINE, start=1)
    ],
    "sources": [{"id": 1, "url": "https://example.com/market", "title": "Market review", "status": "verified"}],
    "warnings": [],
}  # fmt: skip
