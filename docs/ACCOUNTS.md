# Accounts: how sign up, sign in and verification work (G1)

Status: DRAFT for approval by both module owners (research agent and chatbot), 29 Nov 2026. Built: the API (G2-G5,
G8), owners on reports and chats (G7), the account page and "My reports & chats" (G9), and the web pages (G6).

## Switching accounts on

Accounts are OFF by default: nothing needs an account and the app works exactly as before. To switch them on, add
`ACCOUNTS_REQUIRED=true` to `.env` and restart the API. Then `/app` sends signed-out visitors to Sign in, and every
person sees only their own reports and chats. The landing page stays public. The old Streamlit screen does not sign in,
so it only works with accounts off.

Web pages: `/signup`, `/signin`, `/verify`, `/forgot-password`, `/reset-password`, `/account`, `/library`.

## Decisions

| Question | Decision |
| --- | --- |
| Where do accounts live? | In our own FastAPI app (`app/auth`, routes under `/api/auth`), in a local SQLite file (`ACCOUNTS_DB`, default `data/accounts.sqlite`, git-ignored). No outside account service. |
| How do people sign in? | Email and password. Passwords are stored only as scrypt hashes with a random salt (Python standard library). |
| How does the browser stay signed in? | An `rp_session` cookie: HttpOnly (page scripts cannot read it), SameSite=Lax, Secure on https (`COOKIE_SECURE`). The database keeps only a SHA-256 fingerprint of the token. Without "remember me" the cookie ends when the browser closes (at most 24 h on the server); with it, 30 days. |
| Which email service? | None needed locally: with `SMTP_HOST` empty, every account email is saved as a `.eml` file in `MAIL_OUTBOX` (default `data/outbox`, git-ignored), the test mailbox. For real emails set `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` and `MAIL_FROM` in `.env` (any SMTP service, for example a Gmail app password, Brevo or Resend). |
| How are reports tied to users? (G7, next) | Every research run, chat session and report in the chatbot's knowledge base gets an `owner` (the user id). Lists show only your own; another user's id answers 404. Reports made before accounts go to the first account created. |
| Can accounts be switched off? | Yes (G6): `ACCOUNTS_REQUIRED=false` (the default) and nothing requires an account; the app works exactly as before. |
| What does deleting an account remove? (G9) | The account, its sign-ins and links, every research run it started (record, checkpoint, events), those reports in the chatbot's knowledge base, and its chats. Items made before accounts existed are not deleted with the first account: it never created them. |

## The flows

- **Sign up** (`POST /api/auth/signup`): name, email, password. The reply is always "check your email", whether the
  address already has an account or not (G8). A new account gets a verification link; an existing verified owner gets
  a notice ("someone tried to sign up with your email"); an unverified one gets a fresh link.
- **Verify** (`POST /api/auth/verify`): the link is valid for 24 hours and works once; opening it signs the person in.
  Until then the account cannot sign in. "Resend link": `POST /api/auth/resend-verification`.
- **Sign in / out**: `POST /api/auth/signin` (with `remember`), `POST /api/auth/signout`, and
  `POST /api/auth/signout-all` (every browser). `GET /api/auth/me` says who is signed in.
- **Forgot password**: `POST /api/auth/forgot-password` (always "check your email") sends a link valid for 1 hour,
  once. `POST /api/auth/reset-password` sets the new password, signs out every browser and signs this one in.

## Password rules (G2)

At least 8 and at most 200 characters, not only spaces, not one of the most common passwords, and not containing the
email address. The reason is shown in plain words.

## Security (G8)

- Nobody can find out which emails have accounts: sign up, forgot password and resend always give the same reply; a
  wrong email and a wrong password get the same error and take the same time.
- 5 wrong passwords for one email within 10 minutes pause its sign-in for a minute; at most 3 account emails per
  address and kind per hour.
- Account forms sent by another website are refused (`Origin` / `Sec-Fetch-Site` checked against `ALLOWED_ORIGINS`);
  the cookie is SameSite=Lax.
- Every account event (sign up, verify, sign in, failures, resets, sign-outs) goes to the `security_events` table with
  time, user and IP address; passwords and links never do.

## Settings (.env, all optional)

`ACCOUNTS_DB`, `SESSION_DAYS` (30), `SHORT_SESSION_HOURS` (24), `VERIFY_LINK_HOURS` (24), `RESET_LINK_HOURS` (1),
`COOKIE_SECURE` (false), `APP_BASE_URL` (http://localhost:3000, used in email links), `ALLOWED_ORIGINS`,
`MAIL_OUTBOX`, `MAIL_FROM`, `SMTP_HOST`, `SMTP_PORT` (587), `SMTP_USER`, `SMTP_PASSWORD`.

## Not included yet

Sign-in with Google, two-factor sign-in, an admin page. Each can be added later without changing the above.

## Approval

- Research agent owner: ______
- Chatbot owner: ______
