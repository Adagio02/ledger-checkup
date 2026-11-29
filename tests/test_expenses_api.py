import base64
import importlib

import pytest
from fastapi.testclient import TestClient

# A 1x1 PNG: enough to pass the "is this an image" check without needing Pillow.
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    from app import main, receipts, store
    importlib.reload(store)
    importlib.reload(main)

    async def fake_read(data, categories):
        return {"vendor": "Staples", "date": "2026-08-19", "total": 86.47, "tax": 6.49,
                "category": "Office Supplies", "payment": "Card"}, "ai"
    monkeypatch.setattr(receipts, "read_receipt", fake_read)
    c = TestClient(main.app)
    assert c.post("/auth/signup", json={"email": "owner@example.com", "password": "Correct-horse 7",
                                        "business": "Test Co"}).status_code == 200
    return c


def test_receipt_upload_is_read_matched_and_editable(client):
    scan = client.post("/api/scans/sample").json()
    sid = scan["id"]
    assert scan["summary"]["receipts"]["count"] == 0

    r = client.post(f"/api/scans/{sid}/receipts", files={"file": ("r.png", PNG, "image/png")})
    assert r.status_code == 200, r.text
    body = r.json()
    rec = next(x for x in body["receipts"] if x["id"] == body["receipt_id"])
    assert rec["needs_review"] and rec["read_by"] == "ai"
    assert rec["matched"]["description"] == "STAPLES STORE 0442"
    # The checker now uses the receipt: the uncategorized Staples line gets the receipt's category
    unc = next(i for i in body["issues"] if i["check"] == "uncategorized" and "STAPLES" in i["title"])
    assert unc["fix"]["params"]["category"] == "Office Supplies"
    assert any(i["fix"]["params"].get("kind") == "missing_receipt" for i in body["issues"])

    assert client.get(f"/api/scans/{sid}/receipts/{rec['id']}/image").content == PNG

    edit = {"date": "2026-08-19", "vendor": "Staples", "total": 86.47, "category": "Office Supplies", "payment": "Card"}
    body = client.put(f"/api/scans/{sid}/receipts/{rec['id']}", json=edit).json()
    assert not body["receipts"][0]["needs_review"]
    assert "Office Supplies" in client.get(f"/api/scans/{sid}/export/receipts").text

    body = client.delete(f"/api/scans/{sid}/receipts/{rec['id']}").json()
    assert body["receipts"] == []
    assert client.get(f"/api/scans/{sid}/receipts/{rec['id']}/image").status_code == 404


def test_attach_receipt_to_a_missing_receipt_line(client, monkeypatch):
    from app import receipts

    async def unreadable(data, categories):
        return {"vendor": "", "date": "", "total": None, "tax": 0.0, "category": "", "payment": ""}, "manual"
    sid = client.post("/api/scans/sample").json()["id"]
    client.post(f"/api/scans/{sid}/receipts/manual",
                json={"date": "2026-09-02", "vendor": "Corner Store", "total": 12.5, "payment": "Cash"})
    body = client.get(f"/api/scans/{sid}").json()
    missing = next(i for i in body["issues"] if i["fix"]["params"].get("kind") == "missing_receipt")
    monkeypatch.setattr(receipts, "read_receipt", unreadable)
    body = client.post(f"/api/scans/{sid}/receipts", data={"link_txn": missing["records"][0]},
                       files={"file": ("r.png", PNG, "image/png")}).json()
    linked = next(x for x in body["receipts"] if x["id"] == body["receipt_id"])
    assert linked["matched"]["id"] == missing["records"][0]
    assert not any(i["records"] == missing["records"] and i["fix"]["params"].get("kind") == "missing_receipt"
                   for i in body["issues"])


def test_rejects_non_images(client):
    sid = client.post("/api/scans/sample").json()["id"]
    r = client.post(f"/api/scans/{sid}/receipts", files={"file": ("x.pdf", b"%PDF-1.4", "application/pdf")})
    assert r.status_code == 400


def test_monthly_cleanup_close_and_lock(client):
    scan = client.post("/api/scans/sample").json()
    sid = scan["id"]
    assert [m["month"] for m in scan["months"]] == ["2026-08", "2026-09", "2026-10"]

    detail = client.get(f"/api/scans/{sid}/months/2026-10").json()
    report = detail["report"]
    assert report["label"] == "October 2026" and not detail["closed"]
    categorize = next(s for s in report["steps"] if s["key"] == "categorize")
    assert categorize["open"] == 2 and categorize["bulk_fixable"] == 1  # Venmo has no safe suggestion

    oct_cats = [i["id"] for i in scan["issues"] if i["month"] == "2026-10" and i["fix"]["action"] == "set_category"]
    body = client.post(f"/api/scans/{sid}/bulk-decision", json={"issue_ids": oct_cats, "decision": "approve"}).json()
    assert body["summary"]["approved"] == len(oct_cats) == 1

    body = client.post(f"/api/scans/{sid}/months/2026-10/close").json()
    assert next(m for m in body["months"] if m["month"] == "2026-10")["closed"]
    assert client.post(f"/api/scans/{sid}/months/2026-10/close").status_code == 409

    # Changing a closed month's books is blocked until it is reopened
    locked = next(i for i in body["issues"] if i["month"] == "2026-10" and i["status"] == "open"
                  and i["fix"]["action"] == "add_ledger_entry")
    r = client.post(f"/api/scans/{sid}/issues/{locked['id']}/decision", json={"decision": "approve"})
    assert r.status_code == 409 and "closed" in r.json()["detail"]

    page = client.get(f"/api/scans/{sid}/months/2026-10/report")
    assert page.status_code == 200 and "October 2026" in page.text and "Net profit" in page.text

    client.post(f"/api/scans/{sid}/months/2026-10/reopen")
    r = client.post(f"/api/scans/{sid}/issues/{locked['id']}/decision", json={"decision": "approve"})
    assert r.status_code == 200
    assert client.get(f"/api/scans/{sid}/months/2099-01").status_code == 404


def test_chat_fallback_knows_about_months_and_receipts(client):
    sid = client.post("/api/scans/sample").json()["id"]
    a = client.post(f"/api/scans/{sid}/chat", json={"message": "How do I close this month?", "month": "2026-09"}).json()
    assert "September 2026" in a["answer"]
    a = client.post(f"/api/scans/{sid}/chat", json={"message": "How are my receipts looking?"}).json()
    assert "receipt" in a["answer"].lower()


def test_old_database_gets_upgraded(tmp_path, monkeypatch):
    import sqlite3
    db = tmp_path / "old.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE scans (id TEXT PRIMARY KEY, name TEXT, created_at TEXT, dataset TEXT, issues TEXT, "
                  "audit TEXT, chat TEXT)")
        c.execute("INSERT INTO scans VALUES ('abc', 'Old', '2026-01-01', ?, '[]', '[]', '[]')",
                  ('{"bank": [], "ledger": [], "invoices": []}',))
    monkeypatch.setenv("DB_PATH", str(db))
    from app import store
    importlib.reload(store)
    store.init()
    assert store.get("abc", "") is None  # unowned until the first account claims it
    with sqlite3.connect(db) as c:
        c.execute("UPDATE scans SET owner_id = 'u1'")
    scan = store.get("abc", "u1")
    assert scan.closes == {} and scan.dataset.receipts == []
