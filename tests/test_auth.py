import importlib
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    monkeypatch.delenv("ALLOW_SIGNUP", raising=False)
    from app import auth, main, store
    importlib.reload(store)
    importlib.reload(auth)
    importlib.reload(main)
    return main.app


def signup(app, email, business="Biz", password="Str0ng-Pass!word"):
    c = TestClient(app)
    r = c.post("/auth/signup", json={"email": email, "password": password, "business": business})
    assert r.status_code == 200, r.text
    return c


def test_pages_require_login(app):
    c = TestClient(app)
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert c.get("/login").status_code == 200
    assert c.get("/api/scans").status_code == 401
    assert c.post("/api/scans/sample").status_code == 401


def test_businesses_never_see_each_others_data(app):
    alice = signup(app, "alice@example.com", "Alice's Bakery")
    bob = signup(app, "bob@example.com", "Bob's Plumbing")
    scan = alice.post("/api/scans/sample").json()
    sid = scan["id"]
    issue = scan["issues"][0]["id"]

    assert [s["id"] for s in alice.get("/api/scans").json()] == [sid]
    assert bob.get("/api/scans").json() == []
    # Every scan route answers "not found" to another business, so ids can't even be probed.
    for method, path, body in [
        ("get", f"/api/scans/{sid}", None),
        ("delete", f"/api/scans/{sid}", None),
        ("post", f"/api/scans/{sid}/rescan", None),
        ("post", f"/api/scans/{sid}/issues/{issue}/decision", {"decision": "approve"}),
        ("post", f"/api/scans/{sid}/bulk-decision", {"issue_ids": [issue], "decision": "approve"}),
        ("post", f"/api/scans/{sid}/chat", {"message": "hi"}),
        ("get", f"/api/scans/{sid}/export/ledger", None),
        ("get", f"/api/scans/{sid}/months/2026-01", None),
        ("get", f"/api/scans/{sid}/months/2026-01/report", None),
        ("post", f"/api/scans/{sid}/receipts/manual",
         {"date": "2026-01-05", "vendor": "X", "total": 10}),
    ]:
        r = getattr(bob, method)(path, json=body) if body else getattr(bob, method)(path)
        assert r.status_code == 404, (method, path, r.status_code)
    # ...and Alice's data is untouched
    assert alice.get(f"/api/scans/{sid}").json()["summary"]["approved"] == 0


def test_first_account_claims_existing_data(tmp_path, monkeypatch):
    """Scans saved before accounts existed go to the admin (first) account; later accounts start empty."""
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE scans (id TEXT PRIMARY KEY, name TEXT, created_at TEXT, dataset TEXT, "
                 "issues TEXT, audit TEXT, chat TEXT, closes TEXT DEFAULT '{}')")
    conn.execute("INSERT INTO scans VALUES ('old1', 'Felipe Co', '2026-10-01', ?, '[]', '[]', '[]', '{}')",
                 (json.dumps({"bank": [], "ledger": [], "invoices": []}),))
    conn.commit()
    conn.close()
    monkeypatch.setenv("DB_PATH", str(db))
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    from app import auth, main, store
    importlib.reload(store)
    importlib.reload(auth)
    importlib.reload(main)

    owner = TestClient(main.app)
    r = owner.post("/auth/signup", json={"email": "owner@example.com", "password": "Str0ng-Pass!word", "business": "F"})
    assert r.json()["claimed_scans"] == 1
    assert [s["id"] for s in owner.get("/api/scans").json()] == ["old1"]
    assert owner.get("/api/scans/old1").status_code == 200

    other = signup(main.app, "new@example.com")
    assert other.get("/api/scans").json() == []
    assert other.get("/api/scans/old1").status_code == 404


def test_login_logout_and_bad_passwords(app):
    signup(app, "carol@example.com", password="Str0ng-Pass!word")
    c = TestClient(app)
    assert c.post("/auth/login", json={"email": "carol@example.com", "password": "nope"}).status_code == 401
    assert c.post("/auth/login", json={"email": "nobody@example.com", "password": "x"}).status_code == 401
    r = c.post("/auth/login", json={"email": "CAROL@example.com ", "password": "Str0ng-Pass!word"})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    assert c.get("/api/scans").status_code == 200
    c.post("/auth/logout")
    assert c.get("/api/scans").status_code == 401


def test_signup_validation(app):
    c = TestClient(app)
    bad = [{"email": "not-an-email", "password": "Str0ng-Pass!word", "business": "B"},
           {"email": "a@example.com", "password": "short", "business": "B"},
           {"email": "a@example.com", "password": "Str0ng-Pass!word", "business": "  "}]
    for body in bad:
        assert c.post("/auth/signup", json=body).status_code == 400
    signup(app, "dup@example.com")
    assert c.post("/auth/signup", json={"email": "Dup@Example.com", "password": "Str0ng-Pass!word",
                                        "business": "B"}).status_code == 409


def test_passwords_are_hashed_not_stored(app, tmp_path):
    signup(app, "dan@example.com", password="My secret pw 9!")
    rows = sqlite3.connect(tmp_path / "test.db").execute("SELECT password FROM users").fetchall()
    assert rows[0][0].startswith("scrypt$") and "My secret pw 9!" not in rows[0][0]
    tokens = sqlite3.connect(tmp_path / "test.db").execute("SELECT token_hash FROM sessions").fetchall()
    assert all(len(t[0]) == 64 for t in tokens)  # only SHA-256 of the cookie is kept


def test_too_many_wrong_passwords_are_blocked(app):
    signup(app, "erin@example.com", password="Str0ng-Pass!word")
    c = TestClient(app)
    for _ in range(10):
        c.post("/auth/login", json={"email": "erin@example.com", "password": "wrong"})
    r = c.post("/auth/login", json={"email": "erin@example.com", "password": "Str0ng-Pass!word"})
    assert r.status_code == 429


def test_change_password_logs_out_other_devices(app):
    phone = signup(app, "fay@example.com", password="Str0ng-Pass!word")
    laptop = TestClient(app)
    laptop.post("/auth/login", json={"email": "fay@example.com", "password": "Str0ng-Pass!word"})
    assert phone.post("/auth/password", json={"current": "wrong", "new": "Brand new pw 9!"}).status_code == 400
    assert phone.post("/auth/password", json={"current": "Str0ng-Pass!word", "new": "Brand new pw 9!"}).status_code == 200
    assert phone.get("/api/scans").status_code == 200
    assert laptop.get("/api/scans").status_code == 401
    assert TestClient(app).post("/auth/login", json={"email": "fay@example.com",
                                                     "password": "Brand new pw 9!"}).status_code == 200


def test_delete_account_removes_data(app):
    c = signup(app, "gus@example.com", password="Str0ng-Pass!word")
    sid = c.post("/api/scans/sample").json()["id"]
    assert c.post("/auth/delete-account", json={"password": "wrong"}).status_code == 400
    assert c.post("/auth/delete-account", json={"password": "Str0ng-Pass!word"}).status_code == 200
    assert c.get("/api/scans").status_code == 401
    again = signup(app, "gus@example.com", password="Str0ng-Pass!word")
    assert again.get("/api/scans").json() == [] and again.get(f"/api/scans/{sid}").status_code == 404


def test_cross_site_requests_are_blocked(app):
    c = signup(app, "hal@example.com")
    r = c.post("/api/scans/sample", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert c.post("/api/scans/sample", headers={"Origin": "http://testserver"}).status_code == 200


def test_signups_can_be_closed(app, monkeypatch):
    signup(app, "owner@example.com")
    monkeypatch.setenv("ALLOW_SIGNUP", "off")
    r = TestClient(app).post("/auth/signup", json={"email": "x@example.com", "password": "Str0ng-Pass!word",
                                                   "business": "X"})
    assert r.status_code == 403


def test_login_cookie_secure_flag(monkeypatch):
    from starlette.requests import Request
    from starlette.responses import Response
    from app import auth

    def cookie_for(headers, env):
        if env is None:
            monkeypatch.delenv("SECURE_COOKIES", raising=False)
        else:
            monkeypatch.setenv("SECURE_COOKIES", env)
        req = Request({"type": "http", "scheme": "http", "headers": headers, "path": "/", "query_string": b""})
        resp = Response()
        auth.set_cookie(resp, req, "tok")
        return resp.headers["set-cookie"].lower()

    assert "secure" not in cookie_for([], None)                                  # plain HTTP on the IP
    assert "secure" in cookie_for([(b"x-forwarded-proto", b"https")], None)      # behind Caddy with HTTPS
    assert "secure" in cookie_for([], "on")                                      # domain set: always Secure
    assert "httponly" in cookie_for([], "on") and "samesite=lax" in cookie_for([], "on")
