"""Accounts: sign up, sign in, sign out (email and password; no email verification for now).

    passwords.py   hashing and checking passwords (scrypt from the standard library)
    store.py       the local accounts database (users and sign-in sessions, SQLite)
    app/api/auth.py  the HTTP routes under /api/auth
"""
