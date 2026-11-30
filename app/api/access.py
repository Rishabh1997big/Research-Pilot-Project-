"""Who may open which report and chat (G7), when ACCOUNTS_REQUIRED is on.

With the switch off (the default) every function here returns at once without reading anything: the app works
exactly as before accounts existed, and the accounts database is never opened.

With it on:
- every report, research run and chat route needs a signed-in account (401 E_UNAUTHORIZED otherwise);
- a route with a report or chat id in its path (run_id, report_id, session_id) answers 404 for anyone but the owner,
  the same reply as for an id that does not exist, so nobody can find out which ids exist;
- an item without a recorded owner (made before accounts) belongs to the first account created;
- creating a run, a chat or a new report records the owner; lists show only the person's own items.
A research run and its report share one id, so both are kind "report"; chats are kind "chat".
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Annotated, TypeVar

from fastapi import Cookie, Depends, HTTPException, Request

from app.api.auth import E_UNAUTHORIZED, MESSAGES, get_accounts
from app.auth.store import AccountStore, User
from app.config import settings

REPORT, CHAT = "report", "chat"
_PATH_KINDS = (("run_id", REPORT), ("report_id", REPORT), ("session_id", CHAT))
_NOT_FOUND = {
    "/api/research": ("E_RUN_NOT_FOUND", "No research run with this id exists."),
    "/api/reports": ("E_REPORT_NOT_FOUND", "That report does not exist."),
    "/api/analysis": ("E_REPORT_NOT_FOUND", "That report does not exist."),  # D7: same reply as a missing report
    "/api/sessions": ("E_SESSION_NOT_FOUND", "Session not found"),
}
T = TypeVar("T")


def accounts_required() -> bool:
    return bool(getattr(settings, "accounts_required", False))


def _accounts(request: Request) -> AccountStore:
    """The accounts store, honouring test overrides; only ever called with the switch on."""
    factory = request.app.dependency_overrides.get(get_accounts, get_accounts)
    return factory()


def viewer(request: Request, rp_session: Annotated[str | None, Cookie()] = None) -> User | None:
    """The signed-in user when accounts are required (401 without one); None when they are not (no checks at all)."""
    if not accounts_required():
        return None
    user = _accounts(request).user_for_token(rp_session)
    if user is None:
        raise HTTPException(401, detail={"code": E_UNAUTHORIZED, "message": MESSAGES[E_UNAUTHORIZED]})
    return user


Viewer = Annotated[User | None, Depends(viewer)]


def guard(request: Request, user: Viewer) -> None:
    """Router dependency: a report or chat id in the path must belong to the signed-in user."""
    if user is None:
        return
    accounts = _accounts(request)
    for param, kind in _PATH_KINDS:
        item = request.path_params.get(param)
        if item is None or can_open(accounts, kind, str(item), user):
            continue
        if kind == REPORT and request.method == "PUT" and not _report_exists(request, str(item)):
            continue  # saving a brand-new report: the route records this person as its owner
        raise not_found(request.url.path)


def can_open(accounts: AccountStore, kind: str, item_id: str, user: User) -> bool:
    owner = accounts.owner_of(kind, item_id)
    return owner == user.id if owner is not None else accounts.first_user_id() == user.id


def may_open_report(request: Request, report_id: str, user: User | None) -> bool:
    """True when accounts are off, or when `report_id` belongs to the signed-in user."""
    return user is None or can_open(_accounts(request), REPORT, report_id, user)


def record(request: Request, kind: str, item_id: str, user: User | None) -> None:
    """Remember who made a new item (nothing when accounts are not required)."""
    if user is not None:
        _accounts(request).record_owner(kind, item_id, user.id)


def visible(request: Request, kind: str, items: Iterable[T], item_id: str, user: User | None) -> list[T]:
    """`items` (with their id in attribute or key `item_id`) that `user` may see; all of them when not required."""
    items = list(items)
    if user is None:
        return items
    accounts = _accounts(request)
    owners, first = accounts.owned_items(kind), accounts.first_user_id()
    keep = []
    for item in items:
        value = str(item[item_id] if isinstance(item, dict) else getattr(item, item_id))
        if owners.get(value, first) == user.id:
            keep.append(item)
    return keep


def not_found(path: str) -> HTTPException:
    found = [v for prefix, v in _NOT_FOUND.items() if path.startswith(prefix)]
    code, message = found[0] if found else ("E_NOT_FOUND", "Not found")
    return HTTPException(404, detail={"code": code, "message": message})


def _report_exists(request: Request, report_id: str) -> bool:
    registry = getattr(request.app.state, "report_registry", None)
    return bool(registry is not None and registry.exists(report_id))
