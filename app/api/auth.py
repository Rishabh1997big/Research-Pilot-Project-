"""Accounts over HTTP: a username and a password, nothing else (docs/ACCOUNTS.md). Errors always answer
{"detail": {"code": "E_...", "message": "..."}}.

    POST  /api/auth/signup           {username, password}               201 {user} + cookie | 409 E_USERNAME_TAKEN
    POST  /api/auth/signin           {username, password, remember}     200 {user} + cookie | 401 | 429
    POST  /api/auth/signout                                             204, this browser
    POST  /api/auth/signout-all                                         204, every browser of this user (G4)
    GET   /api/auth/me                                                  200 {user} | 401 E_UNAUTHORIZED
    POST  /api/auth/change-password  {current_password, new_password}   200 {user}; other browsers signed out (G9)
    GET   /api/auth/config                                              {"accounts_required": bool} (public)

There is no email, so no verification and no reset link: a forgotten password cannot be recovered.

Security (G8):
- passwords are stored only as salted scrypt hashes; the cookie is HttpOnly and SameSite=Lax;
- an unknown username and a wrong password get the same error and take the same time;
- 5 wrong passwords for one username within 10 minutes pause its sign-in for a minute;
- forms from other websites are refused (Origin / Sec-Fetch-Site checked against ALLOWED_ORIGINS);
- every account event goes to the security log (app.auth.store), never a password.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator

from app.auth import passwords
from app.auth.store import AccountStore, User, UsernameTaken, normal_username
from app.config import settings

logger = logging.getLogger(__name__)

COOKIE = "rp_session"
FAILURES_TO_PAUSE = 5
FAILURE_WINDOW_S = 600.0
PAUSE_S = 60.0
USERNAME = re.compile(r"^[a-z0-9][a-z0-9._-]{2,29}$")

E_USERNAME_TAKEN = "E_USERNAME_TAKEN"
E_WRONG_SIGN_IN = "E_WRONG_SIGN_IN"
E_TOO_MANY_ATTEMPTS = "E_TOO_MANY_ATTEMPTS"
E_UNAUTHORIZED = "E_UNAUTHORIZED"
E_WEAK_PASSWORD = "E_WEAK_PASSWORD"
E_OTHER_SITE = "E_OTHER_SITE"
E_WRONG_PASSWORD = "E_WRONG_PASSWORD"
MESSAGES = {
    E_USERNAME_TAKEN: "This username is taken. Please choose another one.",
    E_WRONG_SIGN_IN: "The username or password is not right.",
    E_TOO_MANY_ATTEMPTS: "Too many wrong passwords. Please wait a minute and try again.",
    E_UNAUTHORIZED: "Please sign in first.",
    E_OTHER_SITE: "This request came from another website and was blocked.",
    E_WRONG_PASSWORD: "Your current password is not right.",
}


# ---- request bodies ----


class SignUp(BaseModel):
    username: str = Field(max_length=60)
    password: str = Field(max_length=passwords.MAX_LENGTH)

    @field_validator("username")
    @classmethod
    def _username(cls, value: str) -> str:
        name = normal_username(value)
        if not USERNAME.match(name):
            raise ValueError("use 3 to 30 letters, digits, dots, dashes or underscores; start with a letter or digit")
        return name


class SignIn(BaseModel):
    username: str = Field(max_length=60)
    password: str = Field(max_length=passwords.MAX_LENGTH)
    remember: bool = False


class ChangePassword(BaseModel):
    current_password: str = Field(max_length=passwords.MAX_LENGTH)
    new_password: str = Field(max_length=passwords.MAX_LENGTH)


# ---- the wrong-password pause ----


class FailedSignIns:
    """Wrong passwords per username (in memory: a restart forgets them, which is fine for a pause of a minute)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = {}

    def paused_for(self, username: str) -> float:
        """Seconds until this username may try again (0 = now)."""
        with self._lock:
            now = self._clock()
            recent = [t for t in self._failures.get(username, []) if now - t <= FAILURE_WINDOW_S]
            self._failures[username] = recent
            if len(recent) < FAILURES_TO_PAUSE:
                return 0.0
            return max(recent[-1] + PAUSE_S - now, 0.0)

    def failed(self, username: str) -> None:
        with self._lock:
            self._failures.setdefault(username, []).append(self._clock())

    def succeeded(self, username: str) -> None:
        with self._lock:
            self._failures.pop(username, None)


# ---- dependencies (tests override them) ----

_store: AccountStore | None = None
_lock = threading.Lock()
FAILED = FailedSignIns()


def get_accounts() -> AccountStore:
    """The process's accounts database, opened on first use."""
    global _store
    with _lock:
        if _store is None:
            _store = AccountStore(settings.accounts_db)
        return _store


def get_failed_sign_ins() -> FailedSignIns:
    return FAILED


Accounts = Annotated[AccountStore, Depends(get_accounts)]
Failed = Annotated[FailedSignIns, Depends(get_failed_sign_ins)]


def same_site_only(
    request: Request,
    origin: Annotated[str | None, Header()] = None,
    sec_fetch_site: Annotated[str | None, Header()] = None,
) -> None:
    """G8: refuse form posts sent by another website (cross-site request forgery). Requests without these headers
    (scripts, tests, the server-side web proxy) are allowed; browsers always send them."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    allowed = {o.strip().rstrip("/") for o in settings.allowed_origins.split(",") if o.strip()}
    if (origin and origin.rstrip("/") not in allowed) or (sec_fetch_site or "").lower() == "cross-site":
        raise _error(403, E_OTHER_SITE)


def current_user(accounts: Accounts, rp_session: Annotated[str | None, Cookie()] = None) -> User | None:
    """The signed-in user, or None (for routes that work with and without an account)."""
    return accounts.user_for_token(rp_session)


def require_user(user: Annotated[User | None, Depends(current_user)]) -> User:
    if user is None:
        raise _error(401, E_UNAUTHORIZED)
    return user


router = APIRouter(prefix="/api/auth", tags=["accounts"], dependencies=[Depends(same_site_only)])


# ---- sign up, in and out ----


@router.post("/signup", status_code=201)
def sign_up(body: SignUp, request: Request, response: Response, accounts: Accounts) -> dict:
    _check_password(body.password, body.username)
    try:
        user = accounts.create_user(body.username, body.password)
    except UsernameTaken:
        raise _error(409, E_USERNAME_TAKEN) from None
    _log(accounts, "signup", user.id, request)
    _start_session(response, accounts, user, remember=False)
    return {"user": user.public()}


@router.post("/signin")
def sign_in(body: SignIn, request: Request, response: Response, accounts: Accounts, failed: Failed) -> dict:
    username = normal_username(body.username)
    wait = failed.paused_for(username)
    if wait > 0:
        _log(accounts, "signin_paused", None, request)
        raise _error(429, E_TOO_MANY_ATTEMPTS, headers={"Retry-After": str(int(wait) + 1)})
    user = accounts.authenticate(username, body.password)
    if user is None:
        failed.failed(username)
        _log(accounts, "signin_failed", None, request)
        raise _error(401, E_WRONG_SIGN_IN)
    failed.succeeded(username)
    _start_session(response, accounts, user, remember=body.remember)
    _log(accounts, "signin", user.id, request, "remember" if body.remember else "")
    return {"user": user.public()}


@router.post("/signout", status_code=204)
def sign_out(
    request: Request, response: Response, accounts: Accounts, rp_session: Annotated[str | None, Cookie()] = None
) -> None:
    user = accounts.user_for_token(rp_session)
    accounts.end_session(rp_session)
    _clear_cookie(response)
    if user is not None:
        _log(accounts, "signout", user.id, request)


@router.post("/signout-all", status_code=204)
def sign_out_everywhere(
    request: Request, response: Response, accounts: Accounts, user: Annotated[User, Depends(require_user)]
) -> None:
    ended = accounts.end_all_sessions(user.id)
    _clear_cookie(response)
    _log(accounts, "signout_everywhere", user.id, request, f"{ended} sign-ins ended")


@router.get("/me")
def me(user: Annotated[User, Depends(require_user)]) -> dict:
    return {"user": user.public()}


@router.get("/config")
def config() -> dict:
    """Public: whether reports and chats need an account (the web app shows sign-in only then)."""
    return {"accounts_required": bool(settings.accounts_required)}


# ---- account page (G9) ----


@router.post("/change-password")
def change_password(
    body: ChangePassword,
    request: Request,
    response: Response,
    accounts: Accounts,
    failed: Failed,
    user: Annotated[User, Depends(require_user)],
) -> dict:
    wait = failed.paused_for(user.username)
    if wait > 0:
        raise _error(429, E_TOO_MANY_ATTEMPTS, headers={"Retry-After": str(int(wait) + 1)})
    if not accounts.check_password(user.id, body.current_password):
        failed.failed(user.username)
        _log(accounts, "password_change_failed", user.id, request)
        raise _error(401, E_WRONG_PASSWORD)
    _check_password(body.new_password, user.username)
    accounts.set_password(user.id, body.new_password)
    ended = accounts.end_all_sessions(user.id)  # every other browser must sign in with the new password
    _start_session(response, accounts, user, remember=False)
    _log(accounts, "password_changed", user.id, request, f"{ended} sign-ins ended")
    return {"user": user.public()}


# ---- helpers ----


def _check_password(password: str, username: str) -> None:
    problem = passwords.password_problem(password, username)
    if problem:
        raise HTTPException(422, detail={"code": E_WEAK_PASSWORD, "message": problem})


def _start_session(response: Response, accounts: AccountStore, user: User, remember: bool) -> None:
    days = settings.session_days if remember else settings.short_session_hours / 24
    token = accounts.new_session(user.id, days)
    max_age = int(settings.session_days * 86400) if remember else None  # None: ends when the browser closes
    response.set_cookie(COOKIE, token, max_age=max_age, path="/", httponly=True, samesite="lax",
                        secure=settings.cookie_secure)  # fmt: skip


def _clear_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE, path="/", httponly=True, samesite="lax", secure=settings.cookie_secure)


def _log(accounts: AccountStore, event: str, user_id: str | None, request: Request, detail: str = "") -> None:
    ip = request.client.host if request.client else ""
    try:
        accounts.log_event(event, user_id, ip, detail)
    except Exception:  # a full disk must not stop a sign-in (fail soft)
        logger.exception("Could not write the security event %s", event)
    logger.info("account event %s user=%s", event, user_id or "-")


def _error(status: int, code: str, headers: dict[str, str] | None = None) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": MESSAGES[code]}, headers=headers)
