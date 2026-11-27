"""Friendly errors for the chatbot (RAGBOT_TASKS.md T10).

When something fails while answering, the person sees a short plain-English sentence, an error code and a reference
(ref), never an exception name, an exception message, a stack trace, a prompt or a key. The full details go to the log,
with the same ref, so a support question ("ref 7f3a2c1d") finds the exact log line.

Classification looks at the exception CLASS NAME and a `status_code` attribute only, so it works for any provider
(Groq, Gemini, and others) without importing their libraries. Anything unrecognised is E_INTERNAL.
"""

from __future__ import annotations

import uuid

E_LLM_RATE_LIMIT = "E_LLM_RATE_LIMIT"
E_LLM_TIMEOUT = "E_LLM_TIMEOUT"
E_LLM_AUTH = "E_LLM_AUTH"
E_LLM_UNAVAILABLE = "E_LLM_UNAVAILABLE"
E_RETRIEVAL = "E_RETRIEVAL"
E_STORE = "E_STORE"
E_INTERNAL = "E_INTERNAL"

MESSAGES = {
    E_LLM_RATE_LIMIT: "The AI service is busy. Please wait a few seconds and try again.",
    E_LLM_TIMEOUT: "The AI service took too long to answer. Please try again.",
    E_LLM_AUTH: "The AI service could not be used because of a server setting. Please tell the administrator.",
    E_LLM_UNAVAILABLE: "The AI service is not reachable right now. Please try again in a moment.",
    E_RETRIEVAL: "Searching the report failed. Please try again.",
    E_STORE: "The knowledge base is not available right now. Please try again in a moment.",
    E_INTERNAL: "Something went wrong while answering. Please try again.",
}


class RetrievalError(Exception):
    """The search step failed (embedding model, vector store, reranker). Raised by the engine, shown as E_RETRIEVAL."""


def new_ref() -> str:
    """A short reference that links what the person sees to the log line with the details."""
    return uuid.uuid4().hex[:8]


def _status_code(exc: BaseException) -> int | None:
    for holder in (exc, getattr(exc, "response", None)):
        code = getattr(holder, "status_code", None)
        if isinstance(code, int):
            return code
    return None


def classify_exception(exc: BaseException) -> tuple[str, str]:
    """(error code, plain message) for `exc`. The message never contains anything from the exception."""
    if isinstance(exc, RetrievalError):
        return E_RETRIEVAL, MESSAGES[E_RETRIEVAL]
    name = type(exc).__name__.lower()
    status = _status_code(exc)
    if "ratelimit" in name or status == 429:
        code = E_LLM_RATE_LIMIT
    elif "timeout" in name or "timedout" in name or isinstance(exc, TimeoutError) or status in (408, 504):
        code = E_LLM_TIMEOUT
    elif "authentication" in name or "permissiondenied" in name or status in (401, 403):
        code = E_LLM_AUTH
    elif "connection" in name or "unavailable" in name or "overloaded" in name or status in (502, 503, 529):
        code = E_LLM_UNAVAILABLE
    elif "chroma" in name or "sqlite" in name or "operationalerror" in name:
        code = E_STORE
    else:
        code = E_INTERNAL
    return code, MESSAGES[code]


def friendly_message(exc: BaseException, ref: str) -> str:
    """The text saved in the chat when answering failed, for example
    "The AI service is busy. Please wait a few seconds and try again. (code E_LLM_RATE_LIMIT, ref 7f3a2c1d)"."""
    code, message = classify_exception(exc)
    return f"{message} (code {code}, ref {ref})"
