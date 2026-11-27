"""FastAPI app. The research routes (RA15) are mounted under /api/research. The chatbot (sessions, chat, documents,
reports) is mounted by app.chatbot.main.mount_chatbot; T24 adds the analysis routes here.

Run:  uv run uvicorn app.api.main:app --reload

Errors always have the shape {"detail": {"code": "E_...", "message": "<plain English>"}}: request validation errors
and unexpected exceptions are turned into that shape here, so no traceback or exception name reaches a client.
"""

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.agents.research.errors import (
    E_CHANGE_UNCLEAR,
    E_INTERNAL,
    E_OUTLINE_INVALID,
    E_TOPIC_INVALID,
    new_ref,
    public_message,
)
from app.api.research import router as research_router
from app.chatbot.main import mount_chatbot
from app.chatbot.warmup import chatbot_lifespan
from app.config import settings

logger = logging.getLogger(__name__)

app = FastAPI(title="ResearchPilot API", version="0.1.0", lifespan=chatbot_lifespan)
app.include_router(research_router)
mount_chatbot(app)  # chat sessions, report chat, company documents and /api/reports (the report knowledge base)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "llm_provider": settings.llm_provider}


@app.exception_handler(RequestValidationError)
def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
    path = request.url.path
    if path.startswith(("/api/sessions", "/api/reports", "/api/documents")):  # the chatbot's routes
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


@app.exception_handler(Exception)
def unexpected(request: Request, exc: Exception) -> JSONResponse:
    ref = new_ref()
    logger.error("Unexpected API error on %s [ref %s]", request.url.path, ref, exc_info=exc)
    body = {"detail": {"code": E_INTERNAL, "message": public_message(E_INTERNAL), "ref": ref}}
    return JSONResponse(status_code=500, content=body)
