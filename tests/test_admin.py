"""The admin role and the separate password / email rules for admins and regular users."""
import importlib
import sqlite3

import pytest
from fastapi.testclient import TestClient

ADMIN_PW = "Admin-Pass-2026!"
USER_PW = "regular99x"


@pytest.fixture()
def make_app(tmp_path, monkeypatch):
    def make(**env):
        monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
        for name in ["LLM_API_KEY", "APP_PASSWORD", "ALLOW_SIGNUP", "ADMIN_EMAIL", "USER_EMAIL_DOMAINS",
                     "USER_PASSWORD_MIN_LENGTH", "USER_PASSWORD_NEEDS", "ADMIN_PASSWORD_MIN_LENGTH",
                     "ADMIN_PASSWORD_NEEDS"]:
            monkeypatch.delenv(name, raising=False)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        from app import auth, main, store
        importlib.reload(store)
        importlib.reload(auth)
        importlib.reload(main)
        return main.app
    return make


def signup(app, email, password, business="Biz"):
    c = TestClient(app)
    return c, c.post("/auth/signup", json={"email": email, "password": password, "business": business})


def test_admin_email_is_admin_and_everyone_else_is_not(make_app):
    app = make_app(ADMIN_EMAIL="Felipe@Example.com")
    other, r = signup(app, "first@example.com", USER_PW)   # signs up first, still not admin
    assert r.status_code == 200 and r.json()["user"]["is_admin"] is False
    admin, r = signup(app, "felipe@example.com", ADMIN_PW)
    assert r.status_code == 200 and r.json()["user"]["is_admin"] is True
    assert admin.get("/auth/status").json()["user"]["is_admin"] is True
    assert other.get("/api/admin/users").status_code == 403
    users = admin.get("/api/admin/users").json()["users"]
    assert [u["email"] for u in users] == ["felipe@example.com", "first@example.com"]


def test_first_account_is_admin_when_no_admin_email(make_app):
    app = make_app()
    _, r = signup(app, "owner@example.com", ADMIN_PW)
    assert r.json()["user"]["is_admin"] is True
    _, r = signup(app, "second@example.com", USER_PW)
    assert r.json()["user"]["is_admin"] is False


def test_admin_and_regular_users_have_different_password_rules(make_app):
    app = make_app(ADMIN_EMAIL="boss@example.com")
    # Regular user defaults: 10+ characters with a letter and a number.
    for bad in ["short1", "onlyletterslong", "1234567890123"]:
        assert signup(app, "u@example.com", bad)[1].status_code == 400
    assert signup(app, "u@example.com", USER_PW)[1].status_code == 200
    # Admin defaults are stricter: 12+ with upper, lower, number and symbol.
    assert signup(app, "boss@example.com", USER_PW)[1].status_code == 400
    r = signup(app, "boss@example.com", "alllowercase12!")[1]
    assert r.status_code == 400 and "capital letter" in r.json()["detail"]
    assert signup(app, "boss@example.com", ADMIN_PW)[1].status_code == 200


def test_rules_are_configurable(make_app):
    app = make_app(ADMIN_EMAIL="boss@example.com", USER_PASSWORD_MIN_LENGTH="14",
                   USER_PASSWORD_NEEDS="upper,symbol", USER_EMAIL_DOMAINS="mybiz.com, @partner.org")
    status = TestClient(app).get("/auth/status").json()
    assert status["password_rules"][:3] == ["At least 14 characters", "Include a capital letter",
                                           "Include a symbol like ! ? # or @"]
    assert status["email_domains"] == ["mybiz.com", "partner.org"]
    r = signup(app, "a@gmail.com", "Long-password-here")[1]
    assert r.status_code == 400 and "@mybiz.com" in r.json()["detail"]
    assert signup(app, "a@mybiz.com", "Long password ok")[1].status_code == 400  # no symbol
    assert signup(app, "a@mybiz.com", "Long-password-ok")[1].status_code == 200
    assert signup(app, "b@partner.org", "Long-password-ok")[1].status_code == 200
    assert signup(app, "boss@example.com", ADMIN_PW)[1].status_code == 200  # admin isn't limited by domain


def test_common_passwords_and_email_name_are_refused(make_app):
    app = make_app()
    signup(app, "owner@example.com", ADMIN_PW)
    assert signup(app, "x@example.com", "password123")[1].status_code == 400
    assert signup(app, "maria@example.com", "maria2026xyz")[1].status_code == 400


def test_admin_can_reset_and_delete_other_accounts(make_app):
    app = make_app(ADMIN_EMAIL="boss@example.com")
    admin, _ = signup(app, "boss@example.com", ADMIN_PW)
    user, _ = signup(app, "u@example.com", USER_PW)
    sid = user.post("/api/scans/sample").json()["id"]
    uid = next(u["id"] for u in admin.get("/api/admin/users").json()["users"] if u["email"] == "u@example.com")
    me = next(u["id"] for u in admin.get("/api/admin/users").json()["users"] if u["email"] == "boss@example.com")

    assert user.post(f"/api/admin/users/{me}/reset-password").status_code == 403
    assert admin.post(f"/api/admin/users/{me}/reset-password").status_code == 400  # not on yourself
    r = admin.post(f"/api/admin/users/{uid}/reset-password").json()
    assert user.get("/api/scans").status_code == 401  # logged out everywhere
    fresh = TestClient(app)
    assert fresh.post("/auth/login", json={"email": "u@example.com", "password": r["temporary_password"]}).status_code == 200
    # admin never sees the user's books through the normal scan pages
    assert admin.get(f"/api/scans/{sid}").status_code == 404

    assert admin.delete(f"/api/admin/users/{uid}").status_code == 200
    assert fresh.get("/api/scans").status_code == 401
    assert [u["email"] for u in admin.get("/api/admin/users").json()["users"]] == ["boss@example.com"]


def test_admin_can_sign_up_even_when_signups_are_closed(make_app):
    app = make_app(ADMIN_EMAIL="boss@example.com")
    signup(app, "early@example.com", USER_PW)
    app = make_app(ADMIN_EMAIL="boss@example.com", ALLOW_SIGNUP="off")
    assert signup(app, "late@example.com", USER_PW)[1].status_code == 403
    assert signup(app, "boss@example.com", ADMIN_PW)[1].status_code == 200


def test_existing_database_gets_roles(make_app, tmp_path):
    """An account made before roles existed: the oldest becomes admin, or the ADMIN_EMAIL one if set."""
    app = make_app()
    signup(app, "old-owner@example.com", ADMIN_PW)
    signup(app, "customer@example.com", USER_PW)
    conn = sqlite3.connect(tmp_path / "test.db")
    conn.execute("UPDATE users SET role = 'user'")
    conn.commit()
    conn.close()
    app = make_app()
    c = TestClient(app)
    assert c.post("/auth/login", json={"email": "old-owner@example.com", "password": ADMIN_PW}).json()["user"]["is_admin"]
    app = make_app(ADMIN_EMAIL="customer@example.com")
    c = TestClient(app)
    assert c.post("/auth/login", json={"email": "customer@example.com", "password": USER_PW}).json()["user"]["is_admin"]
    c2 = TestClient(app)
    assert not c2.post("/auth/login", json={"email": "old-owner@example.com", "password": ADMIN_PW}).json()["user"]["is_admin"]
