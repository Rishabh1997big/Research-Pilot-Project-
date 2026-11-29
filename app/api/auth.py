"""Accounts over HTTP (docs/ACCOUNTS.md). Every route answers {"detail": {"code": "E_...", "message": "..."}} on errors.

    POST /api/auth/signup               {email, name, password}     202 "check your email" (always the same reply)
    POST /api/auth/verify               {token}                     200 {user} + sign-in cookie, or 400 E_LINK_INVALID
    POST /api/auth/resend-verification  {email}                     202 (always the same reply)
    POST /api/auth/signin               {email, password, remember} 200 {user} + cookie | 401 | 403 E_NOT_VERIFIED | 429
    POST /api/auth/signout                                          204, this browser
    POST /api/auth/signout-all                                      204, every browser of this user (G4)
    POST /api/auth/forgot-password      {email}                     202 (always the same reply)
    POST /api/auth/reset-password       {token, password}           200 {user} + cookie; signs out everywhere first (G5)
    GET  /api/auth/me                                               200 {user} | 401 E_UNAUTHORIZED
    PATCH /api/auth/me                  {name}                      200 {user} (G9)
    POST /api/auth/change-password      {current_password, new_password}  200 {user}; other browsers signed out (G9)
    GET  /api/auth/config                                           {"accounts_required": bool} (public)

Security (G8):
- the same reply whether an email has an account or not: sign up, forgot password and resend always say "check your
  email"; a wrong email and a wrong password get the same error; timing is equalised with a password hash either way;
- forms from other websites are refused (Origin / Sec-Fetch-Site checked against ALLOWED_ORIGINS); the cookie is
  HttpOnly and SameSite=Lax;
- 5 wrong passwords in 10 minutes pause sign-in for that email for a minute; at most 3 account emails per address and
  kind per hour;
- every account event goes to the security log (app.auth.store), never a password or a link.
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
from app.auth.mailer import Mailer
from app.auth.store import AccountStore, EmailTaken, User, normal_email
from app.config import settings

logger = logging.getLogger(__name__)

COOKIE = "rp_session"
FAILURES_TO_PAUSE = 5
FAILURE_WINDOW_S = 600.0
PAUSE_S = 60.0
MAILS_PER_HOUR = 3

E_WRONG_SIGN_IN = "E_WRONG_SIGN_IN"
E_TOO_MANY_ATTEMPTS = "E_TOO_MANY_ATTEMPTS"
E_UNAUTHORIZED = "E_UNAUTHORIZED"
E_NOT_VERIFIED = "E_NOT_VERIFIED"
E_LINK_INVALID = "E_LINK_INVALID"
E_WEAK_PASSWORD = "E_WEAK_PASSWORD"
E_OTHER_SITE = "E_OTHER_SITE"
E_WRONG_PASSWORD = "E_WRONG_PASSWORD"
MESSAGES = {
    E_WRONG_SIGN_IN: "The email or password is not right.",
    E_TOO_MANY_ATTEMPTS: "Too many wrong passwords. Please wait a minute and try again.",
    E_UNAUTHORIZED: "Please sign in first.",
    E_NOT_VERIFIED: "Please confirm your email first: open the link we sent you, or ask for a new one.",
    E_LINK_INVALID: "This link is not valid any more (it was used or has expired). Please ask for a new one.",
    E_OTHER_SITE: "This request came from another website and was blocked.",
    E_WRONG_PASSWORD: "Your current password is not right.",
}
CHECK_EMAIL = "Check your email: if this address can be used, we have sent it a link to continue."
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# ---- request bodies ----


class EmailOnly(BaseModel):
    email: str = Field(max_length=254)

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        if not _EMAIL.match(value.strip()):
            raise ValueError("enter a valid email address")
        return normal_email(value)


class SignUp(EmailOnly):
    name: str = Field(min_length=1, max_length=80)
    password: str = Field(max_length=passwords.MAX_LENGTH)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("enter your name")
        return value


class SignIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=passwords.MAX_LENGTH)
    remember: bool = False


class Token(BaseModel):
    token: str = Field(min_length=10, max_length=200)


class NewPassword(Token):
    password: str = Field(max_length=passwords.MAX_LENGTH)


class Rename(BaseModel):
    name: str = Field(min_length=1, max_length=80)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("enter your name")
        return value


class ChangePassword(BaseModel):
    current_password: str = Field(max_length=passwords.MAX_LENGTH)
    new_password: str = Field(max_length=passwords.MAX_LENGTH)


# ---- limits ----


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


class MailLimit:
    """At most MAILS_PER_HOUR account emails per address and kind, so nobody can flood someone's inbox."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._sent: dict[tuple[str, str], list[float]] = {}

    def allow(self, email: str, kind: str) -> bool:
        with self._lock:
            now = self._clock()
            recent = [t for t in self._sent.get((email, kind), []) if now - t <= 3600]
            if len(recent) >= MAILS_PER_HOUR:
                self._sent[(email, kind)] = recent
                return False
            self._sent[(email, kind)] = [*recent, now]
            return True


# ---- dependencies (tests override them) ----

_store: AccountStore | None = None
_mailer: Mailer | None = None
_lock = threading.Lock()
FAILED = FailedSignIns()
MAIL_LIMIT = MailLimit()


def get_accounts() -> AccountStore:
    """The process's accounts database, opened on first use."""
    global _store
    with _lock:
        if _store is None:
            _store = AccountStore(settings.accounts_db)
        return _store


def get_mailer() -> Mailer:
    global _mailer
    with _lock:
        if _mailer is None:
            _mailer = Mailer(settings)
        return _mailer


def get_failed_sign_ins() -> FailedSignIns:
    return FAILED


def get_mail_limit() -> MailLimit:
    return MAIL_LIMIT


Accounts = Annotated[AccountStore, Depends(get_accounts)]
Mails = Annotated[Mailer, Depends(get_mailer)]
Limit = Annotated[MailLimit, Depends(get_mail_limit)]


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


# ---- sign up and verification (G2, G3) ----


@router.post("/signup", status_code=202)
def sign_up(body: SignUp, request: Request, accounts: Accounts, mailer: Mails, limit: Limit) -> dict:
    _check_password(body.password, body.email)
    existing = accounts.user_by_email(body.email)
    if existing is not None:
        passwords.hash_password(body.password)  # the same work as a new account, so the reply time tells nothing
        if limit.allow(existing.email, "signup"):
            if existing.verified:
                _send_existing_notice(mailer, existing)
            else:
                _send_verification(accounts, mailer, existing)
        _log(accounts, "signup_existing_email", existing.id, request)
        return _checked_email()
    try:
        user = accounts.create_user(body.email, body.name, body.password)
    except EmailTaken:  # two sign-ups at the same moment
        return _checked_email()
    limit.allow(user.email, "signup")
    _send_verification(accounts, mailer, user)
    _log(accounts, "signup", user.id, request)
    return _checked_email()


@router.post("/verify")
def verify(body: Token, request: Request, response: Response, accounts: Accounts) -> dict:
    user_id = accounts.use_link(body.token, "verify")
    user = accounts.user(user_id) if user_id else None
    if user is None:
        _log(accounts, "verify_failed", None, request)
        raise _error(400, E_LINK_INVALID)
    accounts.mark_verified(user.id)
    _log(accounts, "verified", user.id, request)
    verified = accounts.user(user.id)
    assert verified is not None
    _start_session(response, accounts, verified, remember=False)
    return {"user": verified.public()}


@router.post("/resend-verification", status_code=202)
def resend_verification(body: EmailOnly, request: Request, accounts: Accounts, mailer: Mails, limit: Limit) -> dict:
    user = accounts.user_by_email(body.email)
    if user is not None and not user.verified and limit.allow(user.email, "verify"):
        _send_verification(accounts, mailer, user)
        _log(accounts, "verification_resent", user.id, request)
    return _checked_email()


# ---- sign in and out (G4) ----


@router.post("/signin")
def sign_in(
    body: SignIn,
    request: Request,
    response: Response,
    accounts: Accounts,
    failed: Annotated[FailedSignIns, Depends(get_failed_sign_ins)],
) -> dict:
    email = normal_email(body.email)
    wait = failed.paused_for(email)
    if wait > 0:
        _log(accounts, "signin_paused", None, request)
        raise _error(429, E_TOO_MANY_ATTEMPTS, headers={"Retry-After": str(int(wait) + 1)})
    user = accounts.authenticate(email, body.password)
    if user is None:
        failed.failed(email)
        _log(accounts, "signin_failed", None, request)
        raise _error(401, E_WRONG_SIGN_IN)
    failed.succeeded(email)
    if not user.verified:  # only said after the right password, so it reveals nothing to a stranger
        _log(accounts, "signin_unverified", user.id, request)
        raise _error(403, E_NOT_VERIFIED)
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


@router.patch("/me")
def rename(body: Rename, request: Request, accounts: Accounts, user: Annotated[User, Depends(require_user)]) -> dict:
    accounts.set_name(user.id, body.name)
    _log(accounts, "name_changed", user.id, request)
    renamed = accounts.user(user.id)
    assert renamed is not None
    return {"user": renamed.public()}


@router.post("/change-password")
def change_password(
    body: ChangePassword,
    request: Request,
    response: Response,
    accounts: Accounts,
    user: Annotated[User, Depends(require_user)],
    failed: Annotated[FailedSignIns, Depends(get_failed_sign_ins)],
) -> dict:
    wait = failed.paused_for(user.email)
    if wait > 0:
        raise _error(429, E_TOO_MANY_ATTEMPTS, headers={"Retry-After": str(int(wait) + 1)})
    if not accounts.check_password(user.id, body.current_password):
        failed.failed(user.email)
        _log(accounts, "password_change_failed", user.id, request)
        raise _error(401, E_WRONG_PASSWORD)
    _check_password(body.new_password, user.email)
    accounts.set_password(user.id, body.new_password)
    ended = accounts.end_all_sessions(user.id)  # every other browser must sign in with the new password
    _start_session(response, accounts, user, remember=False)
    _log(accounts, "password_changed", user.id, request, f"{ended} sign-ins ended")
    return {"user": user.public()}


# ---- forgot password (G5) ----


@router.post("/forgot-password", status_code=202)
def forgot_password(body: EmailOnly, request: Request, accounts: Accounts, mailer: Mails, limit: Limit) -> dict:
    user = accounts.user_by_email(body.email)
    if user is not None and limit.allow(user.email, "reset"):
        token = accounts.new_link(user.id, "reset", settings.reset_link_hours)
        text = RESET_MAIL.format(name=user.name, link=f"{_base()}/reset-password?token={token}",
                                 hours=_hours(settings.reset_link_hours))  # fmt: skip
        mailer.send(user.email, "Reset your ResearchPilot password", text)
        _log(accounts, "reset_requested", user.id, request)
    elif user is None:
        _log(accounts, "reset_requested_unknown_email", None, request)
    return _checked_email()


@router.post("/reset-password")
def reset_password(body: NewPassword, request: Request, response: Response, accounts: Accounts) -> dict:
    user_id = accounts.peek_link(body.token, "reset")  # checked first, used up only when the new password is accepted
    user = accounts.user(user_id) if user_id else None
    if user is None:
        _log(accounts, "reset_failed", None, request)
        raise _error(400, E_LINK_INVALID)
    _check_password(body.password, user.email)
    if accounts.use_link(body.token, "reset") != user.id:  # used by a second request at the same moment
        raise _error(400, E_LINK_INVALID)
    accounts.set_password(user.id, body.password)
    accounts.mark_verified(user.id)  # the link proves the person reads this mailbox
    ended = accounts.end_all_sessions(user.id)
    _log(accounts, "password_reset", user.id, request, f"{ended} sign-ins ended")
    fresh = accounts.user(user.id)
    assert fresh is not None
    _start_session(response, accounts, fresh, remember=False)
    return {"user": fresh.public()}


# ---- emails ----

VERIFY_MAIL = """Hi {name},

Please confirm your email address to finish creating your ResearchPilot account:

{link}

The link works for {hours}. If you did not sign up, you can ignore this email.
"""
EXISTING_MAIL = """Hi {name},

Someone tried to create a ResearchPilot account with this email address, which already has an account.

If it was you, sign in at {base}/signin, or choose a new password at {base}/forgot-password.
If it was not you, you can ignore this email: nothing has changed.
"""
RESET_MAIL = """Hi {name},

Open this link to choose a new password for your ResearchPilot account:

{link}

The link works for {hours} and only once. If you did not ask for this, ignore this email: your password stays the same.
"""


def _send_verification(accounts: AccountStore, mailer: Mailer, user: User) -> None:
    token = accounts.new_link(user.id, "verify", settings.verify_link_hours)
    link = f"{_base()}/verify?token={token}"
    mailer.send(user.email, "Confirm your ResearchPilot account",
                VERIFY_MAIL.format(name=user.name, link=link, hours=_hours(settings.verify_link_hours)))  # fmt: skip


def _send_existing_notice(mailer: Mailer, user: User) -> None:
    text = EXISTING_MAIL.format(name=user.name, base=_base())
    mailer.send(user.email, "Someone tried to sign up with your email", text)


# ---- helpers ----


def _check_password(password: str, email: str) -> None:
    problem = passwords.password_problem(password, email)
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


def _checked_email() -> dict:
    return {"status": "check_email", "message": CHECK_EMAIL}


def _log(accounts: AccountStore, event: str, user_id: str | None, request: Request, detail: str = "") -> None:
    ip = request.client.host if request.client else ""
    try:
        accounts.log_event(event, user_id, ip, detail)
    except Exception:  # a full disk must not stop a sign-in (fail soft)
        logger.exception("Could not write the security event %s", event)
    logger.info("account event %s user=%s", event, user_id or "-")


def _base() -> str:
    return settings.app_base_url.rstrip("/")


def _hours(hours: float) -> str:
    return f"{hours:g} hour" + ("" if hours == 1 else "s")


def _error(status: int, code: str, headers: dict[str, str] | None = None) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": MESSAGES[code]}, headers=headers)
