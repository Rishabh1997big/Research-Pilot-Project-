"""FastAPI app. The research routes (RA15) are mounted under /api/research. The chatbot (sessions, chat, documents,
reports) is mounted by app.chatbot.main.mount_chatbot; the analysis routes (D7) are owner-only through the access guard.

Run:  uv run uvicorn app.api.main:app

Errors always have the shape {"detail": {"code": "E_...", "message": "<plain English>"}}: request validation errors
and unexpected exceptions are turned into that shape here, so no traceback or exception name reaches a client.
"""

import logging
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.agents.research.errors import (
    E_CHANGE_UNCLEAR,
    E_INTERNAL,
    E_OUTLINE_INVALID,
    E_TOPIC_INVALID,
    new_ref,
    public_message,
)
from app.api.access import guard
from app.api.account import router as account_router
from app.api.analysis import forget_analysis
from app.api.analysis import router as analysis_router
from app.api.auth import router as auth_router
from app.api.research import router as research_router
from app.chatbot.main import mount_chatbot
from app.chatbot.warmup import chatbot_lifespan
from app.config import settings
from app.llm.health import HEALTH
from app.llm.provider import PROVIDERS, active_provider, is_configured, model_key_for

logger = logging.getLogger(__name__)

app = FastAPI(title="ResearchPilot API", version="0.1.0", lifespan=chatbot_lifespan)
app.include_router(research_router)
app.include_router(auth_router)  # accounts: sign up, sign in, sign out, me
app.include_router(account_router)  # accounts: my reports & chats, delete the account (G9)
app.include_router(analysis_router, dependencies=[Depends(guard)])  # D7: sentiment and recommendations, owner-only
mount_chatbot(app)  # chat sessions, report chat, company documents and /api/reports (the report knowledge base)
# Deleting a report (by itself, or with its account) also deletes its analysis: it summarises the report's text.
app.state.report_registry.on_delete(lambda report_id: forget_analysis(app, report_id))


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "llm_provider": active_provider(settings)}


@app.get("/health/ai")
def ai_health() -> dict[str, Any]:
    """Which AI services are set up and which models are being skipped right now (after repeated errors or a used-up
    daily quota; see app.llm.health). Read only, no keys: model names and seconds only."""
    primary = active_provider(settings)
    skipped = HEALTH.skipped()
    providers = []
    for name in PROVIDERS:
        if not is_configured(name, settings):
            providers.append({"provider": name, "configured": False, "status": "not_configured"})
            continue
        key = model_key_for(name, settings)
        status = "skipped" if key in skipped else "ok"
        providers.append({"provider": name, "configured": True, "model": key, "status": status,
                          "primary": name == primary, "retry_in_s": skipped.get(key)})  # fmt: skip
    spare = any(p["configured"] for p in providers if p["provider"] != primary)
    return {"primary": primary, "spare_configured": spare, "providers": providers, "skipped_models": skipped}


@app.exception_handler(RequestValidationError)
def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
    path = request.url.path
    if path.startswith(
        ("/api/sessions", "/api/reports", "/api/documents", "/api/auth", "/api/account", "/api/analysis")
    ):
        code = "E_INVALID_INPUT"
    elif path.endswith("/outline"):
        code = E_OUTLINE_INVALID
    elif path.endswith("/changes") or path.endswith("/confirm"):
        code = E_CHANGE_UNCLEAR
    else:
        code = E_TOPIC_INVALID
    first = exc.errors()[0] if exc.errors() else {}
    field = ".".join(str(part) for part in first.get("loc", []) if part != "body") or "body"
    message = f"The request is not valid ({field}: {first.get('msg', 'invalid value')})."
    return JSONResponse(status_code=422, content={"detail": {"code": code, "message": message}})


_CODE_BY_STATUS = {
    400: "E_INVALID_INPUT", 401: "E_UNAUTHORIZED", 403: "E_FORBIDDEN", 404: "E_NOT_FOUND", 409: "E_CONFLICT",
    413: "E_TOO_LARGE", 422: "E_INVALID_INPUT", 429: "E_RATE_LIMITED", 502: "E_UPSTREAM", 503: "E_UNAVAILABLE",
}  # fmt: skip


@app.exception_handler(StarletteHTTPException)
def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    """Rule 6 for every route: a plain-text detail ("Session not found") becomes {"code": "E_...", "message": ...}.
    Details that already have that shape pass through unchanged, and headers (Retry-After) are kept."""
    detail = exc.detail
    if not (isinstance(detail, dict) and "code" in detail):
        message = str(detail) if detail else "The request could not be completed."
        code = _CODE_BY_STATUS.get(exc.status_code, f"E_HTTP_{exc.status_code}")
        if exc.status_code == 404 and "session" in message.lower():
            code = "E_SESSION_NOT_FOUND"
        elif exc.status_code == 404 and "approval" in message.lower():
            code = "E_APPROVAL_NOT_FOUND"
        detail = {"code": code, "message": message}
    return JSONResponse(status_code=exc.status_code, content={"detail": detail}, headers=exc.headers)


@app.exception_handler(Exception)
def unexpected(request: Request, exc: Exception) -> JSONResponse:
    ref = new_ref()
    logger.error("Unexpected API error on %s [ref %s]", request.url.path, ref, exc_info=exc)
    body = {"detail": {"code": E_INTERNAL, "message": public_message(E_INTERNAL), "ref": ref}}
    return JSONResponse(status_code=500, content=body)
