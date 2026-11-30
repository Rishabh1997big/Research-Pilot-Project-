"""RA1: error codes and exceptions (spec section 3.4).

Users only ever see {code, message} with a short ref. The message comes from public_message(code), never from the
exception text, so no stack trace, prompt, provider message or API key can reach an event, an API body or a report
(rule R5). The details go to the log together with the ref.
"""

from __future__ import annotations

import logging
import uuid

logger = logging.getLogger(__name__)

E_TOPIC_INVALID = "E_TOPIC_INVALID"
E_TOPIC_VAGUE = "E_TOPIC_VAGUE"
E_TOPIC_UNSAFE = "E_TOPIC_UNSAFE"
E_RUN_NOT_FOUND = "E_RUN_NOT_FOUND"
E_RUN_BUSY = "E_RUN_BUSY"
E_RUN_NOT_AWAITING = "E_RUN_NOT_AWAITING"
E_OUTLINE_INVALID = "E_OUTLINE_INVALID"
E_CHANGE_UNCLEAR = "E_CHANGE_UNCLEAR"
E_CHANGE_UNSUPPORTED = "E_CHANGE_UNSUPPORTED"
E_LIMIT_REACHED = "E_LIMIT_REACHED"
E_BUDGET_EXCEEDED = "E_BUDGET_EXCEEDED"
E_SEARCH_UNAVAILABLE = "E_SEARCH_UNAVAILABLE"
E_LLM_UNAVAILABLE = "E_LLM_UNAVAILABLE"
E_KB_DELIVERY = "E_KB_DELIVERY"
E_BUSY = "E_BUSY"
E_INTERNAL = "E_INTERNAL"
E_UNAUTHORIZED = "E_UNAUTHORIZED"  # RA15: the optional API key

PUBLIC_MESSAGES: dict[str, str] = {
    E_TOPIC_INVALID: "Please enter a research topic of a few words (3 to 300 characters), not a link or a command.",
    E_TOPIC_VAGUE: "The topic is too vague or too broad. Please choose a narrower topic.",
    E_TOPIC_UNSAFE: "Sorry, this topic cannot be researched. Please choose a different topic.",
    E_RUN_NOT_FOUND: "No research run with this id exists.",
    E_RUN_BUSY: "This run is busy with another step. Please wait until it finishes.",
    E_RUN_NOT_AWAITING: "This run is not waiting for that input right now.",
    E_OUTLINE_INVALID: "The outline could not be accepted after several attempts.",
    E_CHANGE_UNCLEAR: "The change request is unclear. Please say which section to change and how.",
    E_CHANGE_UNSUPPORTED: "This change cannot be made to the report.",
    E_LIMIT_REACHED: "The limit for this run has been reached.",
    E_BUDGET_EXCEEDED: "The run reached its time or cost limit.",
    E_SEARCH_UNAVAILABLE: "Web search is not available right now. Please try again later.",
    E_LLM_UNAVAILABLE: "The language model is not available right now. Please try again later.",
    E_KB_DELIVERY: "The report could not be sent to the chatbot. You can retry the delivery.",
    E_BUSY: "The server is busy. Please try again in a moment.",
    E_INTERNAL: "Something went wrong on our side. Please try again; quote the reference if it happens again.",
    E_UNAUTHORIZED: "A valid API key is required.",
}
ERROR_CODES = frozenset(PUBLIC_MESSAGES)


class ResearchError(Exception):
    """An error with a public code. `message` is safe to show; it defaults to public_message(code)."""

    code = E_INTERNAL

    def __init__(self, code: str | None = None, message: str | None = None) -> None:
        self.code = code or type(self).code
        self.message = message or public_message(self.code)
        super().__init__(self.message)


class SearchUnavailable(ResearchError):
    code = E_SEARCH_UNAVAILABLE


class LLMOutputError(ResearchError):
    """The LLM kept answering in a shape that does not validate."""

    code = E_LLM_UNAVAILABLE


class LLMUnavailable(ResearchError):
    code = E_LLM_UNAVAILABLE


class RunCancelled(ResearchError):
    code = E_INTERNAL

    def __init__(self) -> None:
        super().__init__(E_INTERNAL, "The run was cancelled.")


class BudgetExceeded(ResearchError):
    code = E_BUDGET_EXCEEDED


def new_ref() -> str:
    """A short reference that links what the user sees to the log line with the details."""
    return uuid.uuid4().hex[:8]


def public_message(code: str) -> str:
    return PUBLIC_MESSAGES.get(code, PUBLIC_MESSAGES[E_INTERNAL])


def to_api_error(exc: BaseException, ref: str | None = None) -> dict[str, str]:
    """{code, message, ref} for an API body or an event. Logs the details (with the ref) for anything unexpected."""
    ref = ref or new_ref()
    if isinstance(exc, ResearchError):
        return {"code": exc.code, "message": exc.message, "ref": ref}
    logger.error("Unexpected error [ref %s]", ref, exc_info=exc)
    return {"code": E_INTERNAL, "message": public_message(E_INTERNAL), "ref": ref}
