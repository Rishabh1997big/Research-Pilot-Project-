"""Builds the chatbot's part of the API.

    mount_chatbot(app)        add the chatbot routes and state to an existing FastAPI app (app/api/main.py)
    create_app(settings)      a standalone app with only the chatbot routes (used by the chatbot tests)

Routes: /api/sessions (chats, optionally tied to a report), /api/sessions/{id}/messages (+ /stream), /api/documents
(company documents) and /api/reports (save, list, read and delete research reports; see api/reports.py).

The old HTML chat pages of the training scaffold are not part of the combined project: the Streamlit UI replaces them.
"""

from __future__ import annotations

import logging

from fastapi import Depends, FastAPI

from app.api.access import guard
from app.chatbot.api import chat, documents, reports, sessions
from app.chatbot.bridge import shared_registry
from app.chatbot.config import Settings, get_settings
from app.chatbot.kb.registry import ReportRegistry
from app.chatbot.observability import configure_tracing
from app.chatbot.security import require_api_key
from app.chatbot.storage.json_store import SessionStore

logger = logging.getLogger(__name__)


def _log_effective_settings(settings: Settings) -> None:
    """One line with the switches that decide how report chats behave, so a wrong .env is visible in the log."""
    logger.info(
        "Chatbot settings: router=%s guardrail=%s claim_check=%s query_rewrite=%s hybrid=%s rerank=%s warmup=%s "
        "vector_store=%s data=%s",
        settings.graph_router, settings.guardrail, settings.report_claim_check, settings.query_rewrite,
        settings.hybrid_search, bool(settings.rerank_model.strip()), settings.warmup, settings.vector_store,
        settings.data_dir,
    )  # fmt: skip
    if not settings.graph_router:
        logger.warning("GRAPH_ROUTER is off: report chats cannot give the guaranteed 'not in the report' reply")


def mount_chatbot(app: FastAPI, settings: Settings | None = None, *, share_components: bool = True) -> FastAPI:
    """Attach the chatbot to `app`: state first, then the routers. Returns `app`."""
    settings = settings or get_settings()
    settings.ensure_dirs()
    app.state.settings = settings
    app.state.session_store = SessionStore(settings.sessions_dir)
    # In the real app the registry is shared with the research agent's delivery (bridge.py): one write lock for both.
    app.state.report_registry = shared_registry() if share_components else ReportRegistry(settings.reports_path)
    app.state.components = None  # built lazily by app.chatbot.deps.get_components
    app.state.share_components = share_components  # True in the real app: one set of components for the whole process
    app.state.tracing_enabled = configure_tracing()
    _log_effective_settings(settings)
    # guard (G7): with ACCOUNTS_REQUIRED on, a chat or report id in the path must belong to the signed-in user
    for router in (sessions.router, chat.router, documents.router, reports.router):
        app.include_router(router, dependencies=[Depends(require_api_key), Depends(guard)])
    return app


def create_app(settings: Settings | None = None) -> FastAPI:
    """A standalone chatbot app. Tests pass their own Settings that point at temp folders."""
    application = FastAPI(title="ResearchPilot chatbot")
    mount_chatbot(application, settings, share_components=False)

    @application.get("/health", tags=["meta"])
    def health() -> dict[str, object]:
        return {"status": "ok", "tracing": application.state.tracing_enabled}

    return application
