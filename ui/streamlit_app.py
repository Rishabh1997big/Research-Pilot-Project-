"""Streamlit UI. T10 (topic and outline review), T15 (report) and T25 (analysis, chat) by Aasritha.

Run:  uv run streamlit run ui/streamlit_app.py      (needs the API: uv run uvicorn app.api.main:app)
      UI_USE_MOCK=1 uv run streamlit run ui/streamlit_app.py    fake data, no API needed

Screens are chosen by st.session_state.page:  topic -> outline -> writing -> report -> chat
(the analysis screen is added when the analysis agent exists).
"""

import html
import sys
import uuid
from pathlib import Path

import streamlit as st

# Streamlit puts only this file's folder on the import path; add the project root so `app` can be imported.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import api_client  # noqa: E402
import styles  # noqa: E402

st.set_page_config(page_title="ResearchPilot", page_icon="🧭", layout="centered")
styles.apply()

POLL_SECONDS = 3
WIDGET_PREFIXES = ("title-", "goal-", "subs-", "topic_input")


# ---------- state helpers ----------


def init_state() -> None:
    st.session_state.setdefault("page", "topic")
    st.session_state.setdefault("topic", "")
    st.session_state.setdefault("run_id", None)
    st.session_state.setdefault("sections", [])  # outline being edited; each has a private "key" for widget keys
    st.session_state.setdefault("report", None)
    st.session_state.setdefault("chat_session", None)
    st.session_state.setdefault("chat_messages", [])  # [{"role", "content", "sources"}]


def reset() -> None:
    for name in (
        "page",
        "topic",
        "run_id",
        "sections",
        "report",
        "chat_session",
        "chat_messages",
        "outline_errors",
        "problem",
    ):
        st.session_state.pop(name, None)
    # widget keys of the old outline would otherwise leak into the next one
    for name in [k for k in st.session_state if str(k).startswith(WIDGET_PREFIXES)]:
        st.session_state.pop(name)


def to_editable(sections: list[dict]) -> list[dict]:
    """Add a stable key per section so widgets keep their values when another section is removed."""
    return [{"goal": "", **s, "key": uuid.uuid4().hex[:8]} for s in sections]


def to_outline(sections: list[dict]) -> list[dict]:
    """The outline in API shape: no UI keys, empty subtopic lines dropped, blank-titled sections removed."""
    outline = []
    for s in sections:
        title = s["title"].strip()
        if not title:
            continue
        subtopics = [line.strip() for line in s["subtopics"] if line.strip()]
        outline.append({"id": s["id"], "title": title, "goal": s.get("goal", "").strip(), "subtopics": subtopics})
    return outline


# ---------- API status ----------


@st.cache_data(ttl=30, show_spinner=False)
def api_provider() -> str | None:
    """The API's LLM provider, or None when the API is down.

    Streamlit re-runs this script on every click. Unchecked, a down API made every click wait 3 to 5 seconds on
    Windows (a refused connection is retried, and `localhost` tries IPv6 and then IPv4). So the answer is kept for
    30 seconds and the check gives up after 1 second.
    """
    health = api_client.health()
    return None if health is None else str(health.get("llm_provider", "unknown"))


# ---------- screens ----------


def sidebar() -> None:
    with st.sidebar:
        st.markdown('<div class="brand">🧭 ResearchPilot</div>', unsafe_allow_html=True)
        st.caption("Your AI research analyst")
        # Mock mode never calls the API, so it does not check it either
        if api_client.use_mock():
            st.info("Mock mode (UI_USE_MOCK=1): fake data, no API needed")
        elif provider := api_provider():
            st.success(f"API running ({provider})")
        else:
            st.warning("API not reachable; start it: uv run uvicorn app.api.main:app")
        if st.session_state.page != "topic":
            st.button("Start a new topic", on_click=reset)


EXAMPLE_TOPICS = [
    "State of electric two-wheelers in India",
    "Generative AI in healthcare",
    "Quick commerce in India",
    "Future of renewable energy storage",
]


def use_example(text: str) -> None:
    st.session_state["topic_input"] = text


def topic_screen() -> None:
    styles.hero("ResearchPilot", "Give it a topic. Get a cited report you can trust, steer and chat with.")
    topic = st.text_input(
        "What do you want to research?", key="topic_input", placeholder="e.g. State of electric two-wheelers in India"
    )
    st.caption("Or try an example:")
    columns = st.columns(2)
    for index, example in enumerate(EXAMPLE_TOPICS):
        columns[index % 2].button(
            example, key=f"example-{index}", on_click=use_example, args=(example,), use_container_width=True
        )
    st.write("")
    if st.button("Start research", type="primary", disabled=not topic.strip()):
        start_from_topic(topic.strip())
    problem_panel()


def start_from_topic(topic: str) -> None:
    """Send the topic and wait for the outline; on a problem, keep it (and any suggested topics) for problem_panel."""
    st.session_state.pop("problem", None)
    with st.spinner("Planning the outline..."):
        try:
            result = api_client.start_research(topic)
        except api_client.ApiError as exc:
            st.session_state.problem = {"message": str(exc), "suggestions": exc.suggestions}
            return
    st.session_state.topic = topic
    st.session_state.run_id = result["run_id"]
    st.session_state.sections = to_editable(result["sections"])
    st.session_state.page = "outline"
    st.rerun()


def use_suggestion(text: str) -> None:
    st.session_state["topic_input"] = text
    st.session_state.pop("problem", None)


def problem_panel() -> None:
    """Why the topic was not accepted, with the narrower topics the research agent suggested as buttons."""
    problem = st.session_state.get("problem")
    if not problem:
        return
    st.error(problem["message"])
    if problem["suggestions"]:
        st.caption("Try one of these narrower topics:")
        for index, text in enumerate(problem["suggestions"]):
            st.button(text, key=f"suggestion-{index}", on_click=use_suggestion, args=(text,), use_container_width=True)


def outline_screen() -> None:
    styles.page_header("Review the outline", "Edit, add or remove sections, then approve to start writing.")
    st.markdown(f'<span class="topic-pill">{html.escape(st.session_state.topic)}</span>', unsafe_allow_html=True)
    st.write("")

    sections = st.session_state.sections
    for number, section in enumerate(sections, start=1):
        key = section["key"]
        with st.container(border=True):
            st.markdown(
                f'<div class="sec-head"><span class="badge">{number}</span>Section {number}</div>',
                unsafe_allow_html=True,
            )
            title_col, remove_col = st.columns([6, 1], vertical_alignment="bottom")
            section["title"] = title_col.text_input(f"Section {number} title", section["title"], key=f"title-{key}")
            if remove_col.button("Remove", key=f"remove-{key}"):
                st.session_state.sections = [s for s in sections if s["key"] != key]
                st.rerun()
            section["goal"] = st.text_input(
                "Goal: what this section must answer", section.get("goal", ""), key=f"goal-{key}"
            )
            text = st.text_area(
                "Subtopics (one per line)", "\n".join(section["subtopics"]), key=f"subs-{key}", height=100
            )
            section["subtopics"] = text.splitlines()

    if st.button("Add section"):
        sections.append({"id": None, "title": "", "goal": "", "subtopics": [], "key": uuid.uuid4().hex[:8]})
        st.rerun()

    outline = to_outline(sections)
    problems = api_client.outline_problems(outline) if outline else ["The outline needs at least one section."]
    for problem in problems:
        st.warning(problem)
    for problem in st.session_state.pop("outline_errors", []):  # sent back by the API after the last approve
        st.error(problem)
    if st.button("Approve outline", type="primary", disabled=bool(problems)):
        with st.spinner("Sending the approved outline..."):
            try:
                api_client.approve_outline(st.session_state.run_id, outline)
            except api_client.OutlineRejected as exc:
                st.session_state.outline_errors = exc.problems
                st.rerun()
            except api_client.ApiError as exc:
                st.error(str(exc))
                return
        st.session_state.sections = to_editable(outline)
        st.session_state.page = "writing"
        st.rerun()


DRAFT_NOTE = "Sections appear here as they are written (drafts: the numbered citations are added at the end)."


@st.fragment(run_every=POLL_SECONDS)
def progress_panel() -> None:
    """Asks for the state of the run every few seconds and moves on to the report when it is finished."""
    try:
        info = api_client.get_progress(st.session_state.run_id)
    except api_client.ApiError as exc:
        st.warning(str(exc))
        return
    if info["problem"]:
        st.error(info["problem"])
        return
    if info.get("interrupted"):
        st.warning(api_client.INTERRUPTED_MESSAGE)
        if st.button("Resume", type="primary", key="resume_run"):
            try:
                api_client.resume_research(st.session_state.run_id)
            except api_client.ApiError as exc:
                st.error(str(exc))
                return
            st.rerun()
        return
    if info["status"] in api_client.FINISHED:
        try:
            st.session_state.report = api_client.get_report(st.session_state.run_id)
        except api_client.ApiError as exc:
            st.error(str(exc))
            return
        st.session_state.page = "report"
        st.rerun()
    total = max(info["total"], 1)
    shown_total = info["total"] or len(st.session_state.sections)
    st.progress(min(info["done"] / total, 1.0), text=f"{info['done']} of {shown_total} sections done")
    ready = info.get("ready") or []
    if ready:
        st.caption(DRAFT_NOTE)
    for section in ready:  # each section appears the moment it is written
        st.markdown(f"**✓ {html.escape(section['title'])}**")
        st.markdown(html.escape(section["preview"]))


def writing_screen() -> None:
    styles.page_header("Writing your report", "Outline approved. The agent is now working through each section.")
    st.success("Outline approved")
    for number, section in enumerate(st.session_state.sections, start=1):
        st.markdown(
            '<div class="work-item"><span class="spin"></span>'
            f'<span class="badge">{number}</span>{html.escape(section["title"])}</div>',
            unsafe_allow_html=True,
        )
    progress_panel()


def report_screen() -> None:
    report = st.session_state.report
    styles.page_header(report.get("title") or "Report", "A cited report. Every statement links to its sources.")
    st.markdown(f'<span class="topic-pill">{html.escape(st.session_state.topic)}</span>', unsafe_allow_html=True)
    if report.get("status") == "completed_with_warnings" or report.get("warnings"):
        st.warning("Some parts of this report have notes; read them under the sections they belong to.")
    if st.button("Chat with this report", type="primary"):
        st.session_state.page = "chat"
        st.rerun()
    for section in report.get("sections", []):
        st.subheader(f"{section.get('index', '')}. {section['title']}".lstrip(". "))
        if section.get("status") in ("no_info", "failed", "skipped"):
            st.info("No reliable information was found for this section.")
        else:
            st.markdown(section["text"])
    st.subheader("Sources")
    for source in report.get("sources", []):
        label = source.get("title") or source["url"]
        st.markdown(f"[{source['id']}] [{label}]({source['url']})")


def show_citations(citations: list[dict]) -> None:
    """C1: the report's sources cited in the answer as [n], with links."""
    with st.expander(f"Sources ({len(citations)})"):
        for citation in citations:
            label = citation.get("title") or citation.get("url", "")
            link = f"[{label}]({citation['url']})" if citation.get("url") else label
            st.markdown(f"[{citation['number']}] {link}")


def show_sources(sources: list[dict]) -> None:
    with st.expander(f"Sources ({len(sources)})"):
        for source in sources:
            number = f"[E{source['number']}] " if source.get("number") else ""
            links = " · ".join(f"[link]({url})" for url in source.get("urls", []))
            st.markdown(f"{number}{source.get('section', '')} {links}".strip())


def chat_screen() -> None:
    report = st.session_state.report
    styles.page_header("Chat with your report", "Ask anything about it. Answers come only from the report.")
    st.caption(report.get("title", ""))
    if st.button("Back to the report"):
        st.session_state.page = "report"
        st.rerun()
    if st.session_state.chat_session is None:
        with st.spinner("Opening the chat..."):
            try:
                st.session_state.chat_session = api_client.open_chat(st.session_state.run_id, report)
            except api_client.ApiError as exc:
                st.error(str(exc))
                return
    for message in st.session_state.chat_messages:
        with st.chat_message(message["role"]):
            st.markdown(message["content"])
            if message.get("citations"):
                show_citations(message["citations"])
            elif message.get("sources"):
                show_sources(message["sources"])
    question = st.chat_input("Ask a question about this report")
    if question and question.strip():
        st.session_state.chat_messages.append({"role": "user", "content": question.strip(), "sources": []})
        with st.spinner("Looking in the report..."):
            try:
                reply = api_client.ask(st.session_state.chat_session, question.strip())
            except api_client.ApiError as exc:
                st.session_state.chat_messages.pop()
                st.error(str(exc))
                return
        st.session_state.chat_messages.append(
            {"role": "assistant", "content": reply["answer"], "sources": reply["sources"],
             "citations": reply.get("citations", [])}
        )
        st.rerun()


init_state()
sidebar()
styles.step_tracker(st.session_state.page)
SCREENS = {
    "topic": topic_screen,
    "outline": outline_screen,
    "writing": writing_screen,
    "report": report_screen,
    "chat": chat_screen,
}
SCREENS[st.session_state.page]()
