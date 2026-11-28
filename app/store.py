"""SQLite persistence. One row per scan holds the data, the issues and the audit log as JSON.

Every scan belongs to one business account (owner_id); every read and write is filtered by it."""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from typing import Iterator

from .models import Dataset, Issue

DB_PATH = os.environ.get("DB_PATH", "data/ledger_checkup.db")


@contextmanager
def _conn() -> Iterator[sqlite3.Connection]:
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init() -> None:
    with _conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS scans (
            id TEXT PRIMARY KEY, name TEXT, created_at TEXT,
            dataset TEXT, issues TEXT, audit TEXT, chat TEXT)""")
        columns = {r["name"] for r in c.execute("PRAGMA table_info(scans)")}
        if "closes" not in columns:  # added with the monthly cleanup; older databases get it here
            c.execute("ALTER TABLE scans ADD COLUMN closes TEXT DEFAULT '{}'")
        if "owner_id" not in columns:  # added with accounts; scans from before stay unowned until the
            c.execute("ALTER TABLE scans ADD COLUMN owner_id TEXT")  # first account claims them
        c.execute("CREATE INDEX IF NOT EXISTS scans_owner ON scans (owner_id, created_at)")


class Scan:
    def __init__(self, id: str, name: str, created_at: str, dataset: Dataset, issues: list[Issue],
                 audit: list[dict], chat: list[dict], closes: dict | None = None, owner_id: str = ""):
        self.id, self.name, self.created_at, self.owner_id = id, name, created_at, owner_id
        self.dataset, self.issues, self.audit, self.chat = dataset, issues, audit, chat
        self.closes: dict[str, dict] = closes or {}  # month "YYYY-MM" -> {"closed_at", "report"}

    def issue(self, issue_id: str) -> Issue | None:
        return next((i for i in self.issues if i.id == issue_id), None)


def create(owner_id: str, name: str, created_at: str, dataset: Dataset, issues: list[Issue]) -> Scan:
    if not owner_id:
        raise ValueError("A scan needs an owner")
    scan = Scan(uuid.uuid4().hex[:12], name, created_at, dataset, issues, [], [], owner_id=owner_id)
    save(scan)
    return scan


def save(scan: Scan) -> None:
    with _conn() as c:
        owner = c.execute("SELECT owner_id FROM scans WHERE id = ?", (scan.id,)).fetchone()
        if owner and owner["owner_id"] != scan.owner_id:
            raise PermissionError("Scan belongs to another account")
        c.execute("INSERT OR REPLACE INTO scans (id, name, created_at, dataset, issues, audit, chat, closes, owner_id) "
                  "VALUES (?,?,?,?,?,?,?,?,?)", (
            scan.id, scan.name, scan.created_at, json.dumps(scan.dataset.to_dict()),
            json.dumps([i.to_dict() for i in scan.issues]), json.dumps(scan.audit), json.dumps(scan.chat),
            json.dumps(scan.closes), scan.owner_id))


def get(scan_id: str, owner_id: str) -> Scan | None:
    if not owner_id:
        return None
    with _conn() as c:
        row = c.execute("SELECT * FROM scans WHERE id = ? AND owner_id = ?", (scan_id, owner_id)).fetchone()
    if not row:
        return None
    return Scan(row["id"], row["name"], row["created_at"], Dataset.from_dict(json.loads(row["dataset"])),
                [Issue.from_dict(i) for i in json.loads(row["issues"])],
                json.loads(row["audit"]), json.loads(row["chat"]), json.loads(row["closes"] or "{}"), row["owner_id"])


def list_scans(owner_id: str) -> list[dict]:
    with _conn() as c:
        rows = c.execute("SELECT id, name, created_at, issues FROM scans WHERE owner_id = ? "
                         "ORDER BY created_at DESC", (owner_id,)).fetchall()
    return [{"id": r["id"], "name": r["name"], "created_at": r["created_at"],
             "open_issues": sum(1 for i in json.loads(r["issues"]) if i["status"] == "open")} for r in rows]


def delete(scan_id: str, owner_id: str) -> bool:
    with _conn() as c:
        return c.execute("DELETE FROM scans WHERE id = ? AND owner_id = ?", (scan_id, owner_id)).rowcount > 0
