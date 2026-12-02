"""The account's own data (G9): "My reports & chats" and deleting the account.

    GET    /api/account/library   {"reports": [... each with its chats ...], "other_chats": [...]}
    DELETE /api/account           {password}  -> 204: the account, its research runs, their reports in the chatbot's
                                  knowledge base and its chats are deleted; every sign-in ends

The library lists what the signed-in person owns (app.api.access); with ACCOUNTS_REQUIRED off it lists everything,
like the other lists. Deleting needs the password again. Items made before accounts existed (owned by the first
account only by default) are not deleted with that account: they were never created by it.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Cookie, Depends, Request, Response
from pydantic import BaseModel, Field

from app.api import auth
from app.api.access import CHAT, REPORT, Viewer, visible
from app.api.analysis import forget_analysis
from app.api.research import get_runner
from app.auth import passwords
from app.auth.store import User
from app.chatbot.deps import get_components, get_registry, get_store
from app.chatbot.kb.ingest import delete_report
from app.chatbot.services import forget_chat_data
from app.chatbot.storage.json_store import SessionNotFoundError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/account", tags=["accounts"], dependencies=[Depends(auth.same_site_only)])


class DeleteAccount(BaseModel):
    password: str = Field(max_length=passwords.MAX_LENGTH)


@router.get("/library")
def library(request: Request, user: Viewer, runner: Any = Depends(get_runner)) -> dict:
    """Your reports (newest first), each with the chats about it, and your chats that are not about one of them."""
    registry, store = get_registry(request), get_store(request)
    runs = visible(request, REPORT, runner.list(), "run_id", user)
    chats = visible(request, CHAT, store.list(), "id", user)
    by_report: dict[str, list[dict]] = {}
    for chat in chats:
        if chat.report_id:
            by_report.setdefault(chat.report_id, []).append(_chat(chat))
    reports = []
    for run in runs:
        run_id = str(run["run_id"])
        reports.append({
            "run_id": run_id, "topic": run.get("topic", ""), "status": run.get("status", ""),
            "created_at": run.get("created_at", ""), "updated_at": run.get("updated_at", ""),
            "in_chat": registry.exists(run_id), "chats": by_report.pop(run_id, []),
        })  # fmt: skip
    other = [chat for group in by_report.values() for chat in group]
    other += [_chat(chat) for chat in chats if not chat.report_id]
    return {"reports": reports, "other_chats": sorted(other, key=lambda c: c["updated_at"], reverse=True)}


@router.delete("", status_code=204)
def delete_account(
    body: DeleteAccount,
    request: Request,
    response: Response,
    accounts: auth.Accounts,
    user: Annotated[User, Depends(auth.require_user)],
    failed: Annotated[auth.FailedSignIns, Depends(auth.get_failed_sign_ins)],
    runner: Any = Depends(get_runner),
    rp_session: Annotated[str | None, Cookie()] = None,
) -> None:
    wait = failed.paused_for(user.username)
    if wait > 0:
        raise auth._error(429, auth.E_TOO_MANY_ATTEMPTS, headers={"Retry-After": str(int(wait) + 1)})
    if not accounts.check_password(user.id, body.password):
        failed.failed(user.username)
        auth._log(accounts, "account_delete_failed", user.id, request)
        raise auth._error(401, auth.E_WRONG_PASSWORD)
    owned = accounts.owned_items
    runs = [item for item, owner in owned(REPORT).items() if owner == user.id]
    chats = [item for item, owner in owned(CHAT).items() if owner == user.id]
    removed_runs = sum(_delete_run(request, runner, run_id) for run_id in runs)
    removed_chats = sum(_delete_chat(request, chat_id) for chat_id in chats)
    auth._log(accounts, "account_deleted", user.id, request, f"{removed_runs} reports, {removed_chats} chats")
    accounts.delete_user(user.id)  # its sign-ins, links and owner records go with it
    auth._clear_cookie(response)


def _chat(chat: Any) -> dict:
    return {"id": chat.id, "title": chat.title, "updated_at": chat.updated_at, "message_count": chat.message_count,
            "report_id": chat.report_id}  # fmt: skip


def _delete_run(request: Request, runner: Any, run_id: str) -> bool:
    """The run (record, checkpoint, events) and its report in the knowledge base; failures are logged, never fatal."""
    deleted = False
    try:
        deleted = bool(runner.delete(run_id))
    except Exception:
        logger.exception("Deleting research run %s failed", run_id)
    # its analysis too, also when the report never reached the knowledge base (the registry's delete listener then
    # never runs); forget_analysis never raises
    forget_analysis(request.app, run_id)
    registry = get_registry(request)
    if registry.exists(run_id):
        try:
            components = get_components(request)
            if components.store is not None:
                delete_report(run_id, store=components.store, registry=registry)
            else:
                registry.delete(run_id)
            deleted = True
        except Exception:
            logger.exception("Deleting report %s from the knowledge base failed", run_id)
    return deleted


def _delete_chat(request: Request, chat_id: str) -> bool:
    try:
        forget_chat_data(request.app.state, chat_id)
        get_store(request).delete(chat_id)
        return True
    except SessionNotFoundError:
        return False
    except Exception:
        logger.exception("Deleting chat %s failed", chat_id)
        return False
