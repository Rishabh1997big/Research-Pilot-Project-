# Accounts: username and password (G1)

Status: DRAFT for approval by both module owners (research agent and chatbot), 29 Nov 2026. Built and tested: sign up,
sign in and out, owners on reports and chats, the account page and "My reports & chats", and the web pages.

Accounts are deliberately simple: **a username and a password, nothing else.** There is no email, so there is no email
verification and no "forgot password" link. A forgotten password cannot be recovered.

## Switching accounts on

Accounts are OFF by default: nothing needs an account and the app works exactly as before. To switch them on, add
`ACCOUNTS_REQUIRED=true` to `.env` and restart the API. Then `/app` sends signed-out visitors to Sign in, and every
person sees only their own reports and chats. The landing page stays public. The first account created owns every
report and chat made before accounts existed. The old Streamlit screen does not sign in, so it only works with
accounts off.

Web pages: `/signup`, `/signin`, `/account`, `/library` (My reports & chats).

## Decisions

| Question | Decision |
| --- | --- |
| Where do accounts live? | In our own FastAPI app (`app/auth`, routes under `/api/auth` and `/api/account`), in a local SQLite file (`ACCOUNTS_DB`, default `data/accounts.sqlite`, git-ignored). No outside account service. |
| What identifies a person? | A username: 3 to 30 letters, digits, dots, dashes or underscores, starting with a letter or digit, not case-sensitive, unique. |
| How are passwords kept? | Only as scrypt hashes with a random salt (Python standard library). Rules: 8 to 200 characters, not only spaces, not one of the most common passwords, not containing the username. |
| How does the browser stay signed in? | An `rp_session` cookie: HttpOnly (page scripts cannot read it), SameSite=Lax, Secure on https (`COOKIE_SECURE`). The database keeps only a SHA-256 fingerprint of the token. Without "remember me" the cookie ends when the browser closes (at most 24 h on the server); with it, 30 days. |
| How are reports tied to users? (G7) | Every research run (and its report, same id) and every chat has an owner. Lists show only your own; another person's id answers 404, exactly like a missing one. A chat can only be about your own report. |
| What does deleting an account remove? (G9) | The account, its sign-ins, every research run it started (record, checkpoint, events), those reports in the chatbot's knowledge base, and its chats. Items made before accounts existed stay: the first account never created them. |

## Routes

- `POST /api/auth/signup` {username, password}: creates the account and signs in (409 when the username is taken).
- `POST /api/auth/signin` {username, password, remember}; `POST /api/auth/signout`; `POST /api/auth/signout-all`
  (every browser); `GET /api/auth/me`; `POST /api/auth/change-password` {current_password, new_password} (signs out
  every other browser); `GET /api/auth/config` (is ACCOUNTS_REQUIRED on; public).
- `GET /api/account/library` (your reports with their chats); `DELETE /api/account` {password}.

## Security (G8)

- An unknown username and a wrong password get the same error and take the same time.
- 5 wrong passwords for one username within 10 minutes pause its sign-in for a minute.
- Account forms sent by another website are refused (`Origin` / `Sec-Fetch-Site` checked against `ALLOWED_ORIGINS`).
- Every account event (sign up, sign in, failures, password changes, sign-outs, deletion) goes to the `security_events`
  table with time, user and IP address; passwords never do.

## Settings (.env, all optional)

`ACCOUNTS_REQUIRED` (false), `ACCOUNTS_DB`, `SESSION_DAYS` (30), `SHORT_SESSION_HOURS` (24), `COOKIE_SECURE` (false),
`ALLOWED_ORIGINS`.

## Not included

Email (verification, password reset), sign-in with Google, two-factor sign-in, an admin page. Each can be added later.

## Approval

- Research agent owner: ______
- Chatbot owner: ______
