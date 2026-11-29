"""Accounts over HTTP (email and password; no email verification for now).

    POST /api/auth/signup   {"email", "name", "password"}  -> 201 {"user": {...}} and the sign-in cookie
    POST /api/auth/signin   {"email", "password"}          -> 200 {"user": {...}} and the sign-in cookie
    POST /api/auth/signout                                  -> 204, cookie removed
    GET  /api/auth/me                                       -> 200 {"user": {...}}, or 401 E_UNAUTHORIZED

The cookie (rp_session) is HttpOnly (page scripts cannot read it) and SameSite=Lax; set COOKIE_SECURE=true when the
site runs on https. Errors have the usual shape {"detail": {"code": "E_...", "message": "..."}}; a wrong email and a
wrong password get the same reply, so nobody can find out which emails have accounts. After FAILURES_TO_PAUSE wrong
passwords for one email within FAILURE_WINDOW_S, sign-in for it pauses for PAUSE_S.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, HTTPException, Response
from pydantic import BaseModel, Field, field_validator

from app.auth import passwords
from app.auth.store import AccountStore, EmailTaken, User, normal_email
from app.config import settings

COOKIE = "rp_session"
FAILURES_TO_PAUSE = 5
FAILURE_WINDOW_S = 600.0
PAUSE_S = 60.0

E_EMAIL_TAKEN = "E_EMAIL_TAKEN"
E_WRONG_SIGN_IN = "E_WRONG_SIGN_IN"
E_TOO_MANY_ATTEMPTS = "E_TOO_MANY_ATTEMPTS"
E_UNAUTHORIZED = "E_UNAUTHORIZED"
MESSAGES = {
    E_EMAIL_TAKEN: "An account with this email already exists. Sign in instead.",
    E_WRONG_SIGN_IN: "The email or password is not right.",
    E_TOO_MANY_ATTEMPTS: "Too many wrong passwords. Please wait a minute and try again.",
    E_UNAUTHORIZED: "Please sign in first.",
}
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class SignUp(BaseModel):
    email: str = Field(max_length=254)
    name: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=passwords.MIN_LENGTH, max_length=passwords.MAX_LENGTH)

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        if not _EMAIL.match(value.strip()):
            raise ValueError("enter a valid email address")
        return normal_email(value)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("enter your name")
        return value


class SignIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=passwords.MAX_LENGTH)


class FailedSignIns:
    """Wrong passwords per email (in memory: a restart forgets them, which is fine for a pause of a minute)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = {}

    def paused_for(self, email: str) -> float:
        """Seconds until this email may try again (0 = now)."""
        with self._lock:
            now = self._clock()
            recent = [t for t in self._failures.get(email, []) if now - t <= FAILURE_WINDOW_S]
            self._failures[email] = recent
            if len(recent) < FAILURES_TO_PAUSE:
                return 0.0
            return max(recent[-1] + PAUSE_S - now, 0.0)

    def failed(self, email: str) -> None:
        with self._lock:
            self._failures.setdefault(email, []).append(self._clock())

    def succeeded(self, email: str) -> None:
        with self._lock:
            self._failures.pop(email, None)


_store: AccountStore | None = None
_store_lock = threading.Lock()
FAILED = FailedSignIns()


def get_accounts() -> AccountStore:
    """The process's accounts database, opened on first use (tests override this dependency)."""
    global _store
    with _store_lock:
        if _store is None:
            _store = AccountStore(settings.accounts_db)
        return _store


def get_failed_sign_ins() -> FailedSignIns:
    return FAILED


Accounts = Annotated[AccountStore, Depends(get_accounts)]


def current_user(accounts: Accounts, rp_session: Annotated[str | None, Cookie()] = None) -> User | None:
    """The signed-in user, or None (for routes that work with and without an account)."""
    return accounts.user_for_token(rp_session)


def require_user(user: Annotated[User | None, Depends(current_user)]) -> User:
    if user is None:
        raise _error(401, E_UNAUTHORIZED)
    return user


router = APIRouter(prefix="/api/auth", tags=["accounts"])


@router.post("/signup", status_code=201)
def sign_up(body: SignUp, response: Response, accounts: Accounts) -> dict:
    try:
        user = accounts.create_user(body.email, body.name, body.password)
    except EmailTaken:
        raise _error(409, E_EMAIL_TAKEN) from None
    _sign_in(response, accounts, user)
    return {"user": user.public()}


@router.post("/signin")
def sign_in(
    body: SignIn,
    response: Response,
    accounts: Accounts,
    failed: Annotated[FailedSignIns, Depends(get_failed_sign_ins)],
) -> dict:
    email = normal_email(body.email)
    wait = failed.paused_for(email)
    if wait > 0:
        raise _error(429, E_TOO_MANY_ATTEMPTS, headers={"Retry-After": str(int(wait) + 1)})
    user = accounts.authenticate(email, body.password)
    if user is None:
        failed.failed(email)
        raise _error(401, E_WRONG_SIGN_IN)
    failed.succeeded(email)
    _sign_in(response, accounts, user)
    return {"user": user.public()}


@router.post("/signout", status_code=204)
def sign_out(response: Response, accounts: Accounts, rp_session: Annotated[str | None, Cookie()] = None) -> None:
    accounts.end_session(rp_session)
    response.delete_cookie(COOKIE, path="/", httponly=True, samesite="lax", secure=settings.cookie_secure)


@router.get("/me")
def me(user: Annotated[User, Depends(require_user)]) -> dict:
    return {"user": user.public()}


def _sign_in(response: Response, accounts: AccountStore, user: User) -> None:
    token = accounts.new_session(user.id, settings.session_days)
    response.set_cookie(
        COOKIE, token, max_age=int(settings.session_days * 86400), path="/", httponly=True, samesite="lax",
        secure=settings.cookie_secure,
    )  # fmt: skip


def _error(status: int, code: str, headers: dict[str, str] | None = None) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": MESSAGES[code]}, headers=headers)
