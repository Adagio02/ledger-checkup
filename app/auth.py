"""Business accounts: sign-up, login sessions, password hashing, the admin role and password rules.

Each account is one business. One account is the site admin: the one whose email matches ADMIN_EMAIL,
or, if that isn't set, the first account created. Everyone else is a regular user. Admins and regular
users have separate password rules (see PasswordRules), set with environment variables. Passwords are hashed with scrypt (Python standard library, no extra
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
MIN_PASSWORD = 8  # absolute floor; the real rules come from PasswordRules
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")
_SCRYPT = {"n": 2**14, "r": 8, "p": 1}  # ~16 MB and ~50 ms per hash: fine on a micro server


@dataclass
class User:
    id: str
    email: str
    business: str
    created_at: str
    role: str = "user"

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


def admin_email() -> str:
    return os.environ.get("ADMIN_EMAIL", "").strip().lower()


def init() -> None:
    with store._conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE COLLATE NOCASE, business TEXT NOT NULL,
            password TEXT NOT NULL, created_at TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'user')""")
        cols = {r["name"] for r in c.execute("PRAGMA table_info(users)")}
        if "role" not in cols:
            c.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'user'")
        c.execute("""CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, expires_at TEXT NOT NULL)""")
        # Who is admin. With ADMIN_EMAIL set, that account and only that account is admin.
        # Without it, the oldest account is admin (it was the "owner" before roles existed).
        if admin_email():
            c.execute("UPDATE users SET role = CASE WHEN email = ? THEN 'admin' ELSE 'user' END", (admin_email(),))
        elif not c.execute("SELECT 1 FROM users WHERE role = 'admin'").fetchone():
            c.execute("""UPDATE users SET role = 'admin'
                         WHERE id = (SELECT id FROM users ORDER BY created_at, rowid LIMIT 1)""")


# --------------------------------------------------------------------------- password and email rules

def _env_int(name: str, default: int) -> int:
    try:
        return max(MIN_PASSWORD, min(64, int(os.environ.get(name, "").strip())))
    except ValueError:
        return default


NEEDS = {
    "upper": ("a capital letter", lambda pw: any(ch.isupper() for ch in pw)),
    "lower": ("a lowercase letter", lambda pw: any(ch.islower() for ch in pw)),
    "letter": ("a letter", lambda pw: any(ch.isalpha() for ch in pw)),
    "number": ("a number", lambda pw: any(ch.isdigit() for ch in pw)),
    "symbol": ("a symbol like ! ? # or @", lambda pw: any(not ch.isalnum() and not ch.isspace() for ch in pw)),
}
COMMON = {"password", "password1", "password12", "password123", "password1234", "12345678", "123456789",
          "1234567890", "qwerty123", "qwertyuiop", "iloveyou1", "letmein123", "welcome123", "admin123",
          "abc12345", "11111111", "00000000", "passw0rd", "changeme123"}


@dataclass
class PasswordRules:
    min_length: int
    needs: tuple[str, ...]

    @classmethod
    def for_role(cls, role: str) -> "PasswordRules":
        """Rules come from environment variables so the owner can change them without touching code:
        ADMIN_PASSWORD_MIN_LENGTH / ADMIN_PASSWORD_NEEDS and USER_PASSWORD_MIN_LENGTH / USER_PASSWORD_NEEDS.
        NEEDS is a comma list of: upper, lower, letter, number, symbol (or "none")."""
        prefix, length, needs = (("ADMIN", 12, "upper,lower,number,symbol") if role == "admin"
                                 else ("USER", 10, "letter,number"))
        raw = os.environ.get(f"{prefix}_PASSWORD_NEEDS", "").strip().lower() or needs
        picked = tuple(n for n in (x.strip() for x in raw.split(",")) if n in NEEDS)
        return cls(_env_int(f"{prefix}_PASSWORD_MIN_LENGTH", length), picked)

    def describe(self) -> list[str]:
        return [f"At least {self.min_length} characters"] + [f"Include {NEEDS[n][0]}" for n in self.needs] + \
               ["Not a common password, and not your email name"]

    def summary(self) -> str:
        return "; ".join(self.describe()) + "."

    def check(self, password: str, email: str = "") -> None:
        if len(password) > 200:
            raise HTTPException(400, "That password is too long.")
        missing = [NEEDS[n][0] for n in self.needs if not NEEDS[n][1](password)]
        if len(password) < self.min_length or missing:
            msg = f"Use a password of at least {self.min_length} characters"
            if self.needs:
                msg += " that includes " + _join([NEEDS[n][0] for n in self.needs])
            raise HTTPException(400, msg + ".")
        name = email.split("@")[0].lower()
        if password.lower() in COMMON or (len(name) >= 4 and name in password.lower()):
            raise HTTPException(400, "That password is too easy to guess. Avoid common passwords and your email name.")


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def user_email_domains() -> list[str]:
    """USER_EMAIL_DOMAINS: optional comma list. When set, regular users must sign up with an email at one
    of these domains (e.g. "gmail.com, mybiz.com"). The admin is never restricted."""
    raw = os.environ.get("USER_EMAIL_DOMAINS", "")
    return [d.strip().lower().lstrip("@") for d in raw.split(",") if d.strip()]


def check_email_allowed(email: str, role: str) -> None:
    domains = user_email_domains()
    if role != "admin" and domains and email.rsplit("@", 1)[-1] not in domains:
        raise HTTPException(400, "Sign-ups are limited to emails ending in " +
                            _join(["@" + d for d in domains]) + ".")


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


def check_new_password(password: str, role: str = "user", email: str = "") -> None:
    PasswordRules.for_role(role).check(password, email)


# --------------------------------------------------------------------------- accounts

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _user(row) -> User:
    return User(row["id"], row["email"], row["business"], row["created_at"], row["role"])


def user_count() -> int:
    with store._conn() as c:
        return c.execute("SELECT COUNT(*) FROM users").fetchone()[0]


def admin_exists() -> bool:
    with store._conn() as c:
        return c.execute("SELECT 1 FROM users WHERE role = 'admin'").fetchone() is not None


def role_for_new(email: str) -> str:
    """The role a new account with this email would get."""
    if admin_email():
        return "admin" if email.strip().lower() == admin_email() else "user"
    return "user" if user_count() else "admin"


def signups_open() -> bool:
    return os.environ.get("ALLOW_SIGNUP", "on").strip().lower() not in ("off", "false", "0", "no")


def create_user(email: str, password: str, business: str) -> tuple[User, int]:
    """Create an account. The admin account also takes over any scans from before accounts existed,
    so the site owner keeps their data. Returns the user and how many scans it claimed."""
    email = email.strip().lower()
    business = business.strip()[:80]
    if not EMAIL_RE.match(email) or len(email) > 254:
        raise HTTPException(400, "Enter a valid email address.")
    if not business:
        raise HTTPException(400, "Enter your business name.")
    role = role_for_new(email)
    check_email_allowed(email, role)
    check_new_password(password, role, email)
    user = User(uuid.uuid4().hex, email, business, _now().isoformat(timespec="seconds"), role)
    pw = hash_password(password)
    with store._conn() as c:
        if c.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
            raise HTTPException(409, "An account with that email already exists. Try logging in.")
        c.execute("INSERT INTO users (id, email, business, password, created_at, role) VALUES (?,?,?,?,?,?)",
                  (user.id, email, business, pw, user.created_at, role))
        claimed = c.execute("UPDATE scans SET owner_id = ? WHERE owner_id IS NULL OR owner_id = ''",
                            (user.id,)).rowcount if role == "admin" else 0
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
    check_new_password(new, user.role, user.email)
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


# --------------------------------------------------------------------------- admin tools

def list_users() -> list[dict]:
    with store._conn() as c:
        rows = c.execute("""SELECT u.id, u.email, u.business, u.created_at, u.role,
                                   (SELECT COUNT(*) FROM scans s WHERE s.owner_id = u.id) AS scans
                            FROM users u ORDER BY u.role = 'admin' DESC, u.created_at""").fetchall()
    return [dict(r) for r in rows]


def get_user(user_id: str) -> User | None:
    with store._conn() as c:
        row = c.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return _user(row) if row else None


def temporary_password(role: str) -> str:
    """A random password that meets the rules for `role`, e.g. "Kq7m-Xr2p-Bw9t-Hn4c!"."""
    rules = PasswordRules.for_role(role)
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZabcdefghjkmnpqrstuvwxyz23456789"
    while True:
        groups = ["".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(max(4, rules.min_length // 4 + 1))]
        pw = "-".join(groups) + "!"
        if all(NEEDS[n][1](pw) for n in rules.needs) and len(pw) >= rules.min_length:
            return pw


def set_password(user: User, password: str) -> None:
    """Set a password without the old one (admin reset) and log the account out everywhere."""
    with store._conn() as c:
        c.execute("UPDATE users SET password = ? WHERE id = ?", (hash_password(password), user.id))
        c.execute("DELETE FROM sessions WHERE user_id = ?", (user.id,))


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


def require_admin(request: Request) -> User:
    """FastAPI dependency: the logged-in admin, or 403 for everyone else."""
    user = require_user(request)
    if not user.is_admin:
        raise HTTPException(403, "Only the site admin can do that.")
    return user


def is_https(request: Request) -> bool:
    return request.headers.get("x-forwarded-proto", request.url.scheme) == "https"


def secure_cookies_forced() -> bool:
    """SECURE_COOKIES=on (set automatically when the site has a domain) marks the login cookie Secure
    even if a request somehow arrives without HTTPS, so the browser never sends it over plain HTTP."""
    return os.environ.get("SECURE_COOKIES", "").strip().lower() in {"on", "1", "true", "yes"}


def set_cookie(response, request: Request, token: str) -> None:
    response.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax",
                        secure=secure_cookies_forced() or is_https(request), path="/")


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
