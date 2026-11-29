"""Business accounts: sign-up, login sessions and password hashing.

Each account is one business. Passwords are hashed with scrypt (Python standard library, no extra
dependency); only a SHA-256 of each session token is stored, so a copy of the database can't be
used to log in. Sessions live in an HttpOnly, SameSite=Lax cookie.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, Request

from . import store

COOKIE = "lc_session"
SESSION_DAYS = 30
MIN_PASSWORD = 8
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")
_SCRYPT = {"n": 2**14, "r": 8, "p": 1}  # ~16 MB and ~50 ms per hash: fine on a micro server


@dataclass
class User:
    id: str
    email: str
    business: str
    created_at: str


def init() -> None:
    with store._conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE COLLATE NOCASE, business TEXT NOT NULL,
            password TEXT NOT NULL, created_at TEXT NOT NULL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, expires_at TEXT NOT NULL)""")


# --------------------------------------------------------------------------- passwords

def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, dklen=32, **_SCRYPT)
    b64 = lambda b: base64.b64encode(b).decode()
    return f"scrypt${_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}${b64(salt)}${b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, digest = stored.split("$")
        expected = base64.b64decode(digest)
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(expected))
        return hmac.compare_digest(got, expected)
    except (ValueError, TypeError):
        return False


_DUMMY_HASH = hash_password(secrets.token_hex(8))  # so unknown emails take as long as wrong passwords


def check_new_password(password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise HTTPException(400, f"Use a password of at least {MIN_PASSWORD} characters.")
    if len(password) > 200:
        raise HTTPException(400, "That password is too long.")


# --------------------------------------------------------------------------- accounts

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _user(row) -> User:
    return User(row["id"], row["email"], row["business"], row["created_at"])


def user_count() -> int:
    with store._conn() as c:
        return c.execute("SELECT COUNT(*) FROM users").fetchone()[0]


def signups_open() -> bool:
    return os.environ.get("ALLOW_SIGNUP", "on").strip().lower() not in ("off", "false", "0", "no")


def create_user(email: str, password: str, business: str) -> tuple[User, int]:
    """Create an account. The very first account also takes over any scans from before accounts
    existed, so the original owner keeps their data. Returns the user and how many scans it claimed."""
    email = email.strip().lower()
    business = business.strip()[:80]
    if not EMAIL_RE.match(email) or len(email) > 254:
        raise HTTPException(400, "Enter a valid email address.")
    if not business:
        raise HTTPException(400, "Enter your business name.")
    check_new_password(password)
    user = User(uuid.uuid4().hex, email, business, _now().isoformat(timespec="seconds"))
    pw = hash_password(password)
    with store._conn() as c:
        if c.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
            raise HTTPException(409, "An account with that email already exists. Try logging in.")
        first = c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
        c.execute("INSERT INTO users (id, email, business, password, created_at) VALUES (?,?,?,?,?)",
                  (user.id, email, business, pw, user.created_at))
        claimed = c.execute("UPDATE scans SET owner_id = ? WHERE owner_id IS NULL OR owner_id = ''",
                            (user.id,)).rowcount if first else 0
    return user, claimed


def authenticate(email: str, password: str) -> User | None:
    with store._conn() as c:
        row = c.execute("SELECT * FROM users WHERE email = ?", (email.strip().lower(),)).fetchone()
    if not row:
        verify_password(password, _DUMMY_HASH)
        return None
    return _user(row) if verify_password(password, row["password"]) else None


def change_password(user: User, current: str, new: str, keep_token: str | None) -> None:
    if not authenticate(user.email, current):
        raise HTTPException(400, "Your current password is not right.")
    check_new_password(new)
    with store._conn() as c:
        c.execute("UPDATE users SET password = ? WHERE id = ?", (hash_password(new), user.id))
        # log out every other device
        c.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash != ?",
                  (user.id, _token_hash(keep_token or "")))


def update_business(user: User, business: str) -> None:
    business = business.strip()[:80]
    if not business:
        raise HTTPException(400, "Enter your business name.")
    with store._conn() as c:
        c.execute("UPDATE users SET business = ? WHERE id = ?", (business, user.id))


def delete_user(user: User) -> list[str]:
    """Remove the account, its sessions and its scans. Returns the deleted scan ids (for image cleanup)."""
    with store._conn() as c:
        ids = [r["id"] for r in c.execute("SELECT id FROM scans WHERE owner_id = ?", (user.id,))]
        c.execute("DELETE FROM scans WHERE owner_id = ?", (user.id,))
        c.execute("DELETE FROM sessions WHERE user_id = ?", (user.id,))
        c.execute("DELETE FROM users WHERE id = ?", (user.id,))
    return ids


# --------------------------------------------------------------------------- sessions

def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(user: User) -> str:
    token = secrets.token_urlsafe(32)
    with store._conn() as c:
        c.execute("DELETE FROM sessions WHERE expires_at < ?", (_now().isoformat(),))
        c.execute("INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?,?,?)",
                  (_token_hash(token), user.id, (_now() + timedelta(days=SESSION_DAYS)).isoformat()))
    return token


def end_session(token: str | None) -> None:
    if token:
        with store._conn() as c:
            c.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))


def user_for_token(token: str | None) -> User | None:
    if not token:
        return None
    with store._conn() as c:
        row = c.execute("""SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id
                           WHERE s.token_hash = ? AND s.expires_at > ?""",
                        (_token_hash(token), _now().isoformat())).fetchone()
    return _user(row) if row else None


def current_user(request: Request) -> User | None:
    return user_for_token(request.cookies.get(COOKIE))


def require_user(request: Request) -> User:
    """FastAPI dependency: the logged-in business, or 401."""
    user = current_user(request)
    if not user:
        raise HTTPException(401, "Please log in.")
    return user


def is_https(request: Request) -> bool:
    return request.headers.get("x-forwarded-proto", request.url.scheme) == "https"


def set_cookie(response, request: Request, token: str) -> None:
    response.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax",
                        secure=is_https(request), path="/")


# --------------------------------------------------------------------------- brute-force protection

class RateLimiter:
    """Allow at most `limit` events per `window` seconds per key (in memory; the app runs one worker)."""

    def __init__(self, limit: int, window: int):
        self.limit, self.window = limit, window
        self.events: dict[str, deque] = defaultdict(deque)

    def _trim(self, key: str) -> deque:
        q = self.events[key]
        while q and q[0] < time.monotonic() - self.window:
            q.popleft()
        return q

    def blocked(self, key: str) -> bool:
        return len(self._trim(key)) >= self.limit

    def hit(self, key: str) -> None:
        self._trim(key).append(time.monotonic())
        if len(self.events) > 10_000:  # keep memory bounded
            self.events.clear()


login_failures = RateLimiter(limit=10, window=15 * 60)
signups = RateLimiter(limit=5, window=60 * 60)


def client_ip(request: Request) -> str:
    # Caddy appends the real client address as the last X-Forwarded-For entry.
    forwarded = request.headers.get("x-forwarded-for", "")
    return forwarded.split(",")[-1].strip() if forwarded else (request.client.host if request.client else "?")
