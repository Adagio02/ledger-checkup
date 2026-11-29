"""FastAPI app: upload books, review issues, approve fixes, chat with the assistant."""
from __future__ import annotations

import base64
import html
import os
import secrets
from datetime import date
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse,
                               Response)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import auth, cleanup, llm, store
from . import receipts as rc
from .checks import _category_history as category_history, run_all, suggest_category, summarize
from .fixes import FixError, apply_fix, export_csv, now_iso
from .importers import ImportError_, load_csvs
from .models import Receipt, Transaction

BASE = Path(__file__).parent
SAMPLE_DIR = BASE.parent / "sample_data"
MAX_UPLOAD = 5 * 1024 * 1024

app = FastAPI(title="Ledger Checkup")
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
store.init()


auth.init()

CurrentUser = Annotated[auth.User, Depends(auth.require_user)]
AdminUser = Annotated[auth.User, Depends(auth.require_admin)]
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


@app.middleware("http")
async def security(request: Request, call_next):
    """Site-wide protections that run before every request.

    - Until the first business account exists, the old shared APP_PASSWORD (if set) still guards the
      whole site, so nobody else can sign up first and take over the existing data.
    - Changes must come from this site's own pages (blocks cross-site request forgery).
    """
    password = os.environ.get("APP_PASSWORD")
    if password and request.url.path != "/health" and auth.user_count() == 0:
        header = request.headers.get("authorization", "")
        ok = False
        if header.startswith("Basic "):
            try:
                _, _, given = base64.b64decode(header[6:]).decode().partition(":")
                ok = secrets.compare_digest(given, password)
            except Exception:
                ok = False
        if not ok:
            return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="Ledger Checkup"'})
    if request.method in UNSAFE:
        origin = request.headers.get("origin") or request.headers.get("referer")
        if origin and urlsplit(origin).netloc != request.headers.get("host", ""):
            return JSONResponse({"detail": "Request blocked: it did not come from this site."}, status_code=403)
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/")
def index(request: Request):
    if not auth.current_user(request):
        return RedirectResponse("/login", status_code=303)
    return FileResponse(BASE / "templates" / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/login")
def login_page(request: Request):
    if auth.current_user(request):
        return RedirectResponse("/", status_code=303)
    return FileResponse(BASE / "templates" / "login.html")


# --------------------------------------------------------------------------- accounts

class SignupIn(BaseModel):
    email: str
    password: str
    business: str


class LoginIn(BaseModel):
    email: str
    password: str


def _me(user: auth.User) -> dict:
    return {"email": user.email, "business": user.business, "created_at": user.created_at,
            "is_admin": user.is_admin, "password_rules": auth.PasswordRules.for_role(user.role).describe()}


@app.get("/auth/status")
def auth_status(request: Request):
    user = auth.current_user(request)
    first = auth.user_count() == 0
    out = {"user": _me(user) if user else None, "signups_open": auth.signups_open() or first,
           "first_account": first, "password_rules": auth.PasswordRules.for_role("user").describe(),
           "email_domains": auth.user_email_domains()}
    if first:  # the site is still behind APP_PASSWORD at this point, so only the owner sees this
        out["admin_password_rules"] = auth.PasswordRules.for_role("admin").describe()
    return out


@app.post("/auth/signup")
def signup(body: SignupIn, request: Request):
    if not auth.signups_open() and auth.user_count() > 0 and auth.role_for_new(body.email) != "admin":
        raise HTTPException(403, "New sign-ups are closed right now.")
    ip = auth.client_ip(request)
    if auth.signups.blocked(ip):
        raise HTTPException(429, "Too many new accounts from this network. Try again in an hour.")
    user, claimed = auth.create_user(body.email, body.password, body.business)
    auth.signups.hit(ip)
    response = JSONResponse({"user": _me(user), "claimed_scans": claimed})
    auth.set_cookie(response, request, auth.start_session(user))
    return response


@app.post("/auth/login")
def login(body: LoginIn, request: Request):
    key = f"{auth.client_ip(request)}|{body.email.strip().lower()}"
    if auth.login_failures.blocked(key):
        raise HTTPException(429, "Too many wrong passwords. Wait 15 minutes and try again.")
    user = auth.authenticate(body.email, body.password)
    if not user:
        auth.login_failures.hit(key)
        raise HTTPException(401, "That email and password don't match an account.")
    response = JSONResponse({"user": _me(user)})
    auth.set_cookie(response, request, auth.start_session(user))
    return response


@app.post("/auth/logout")
def logout(request: Request):
    auth.end_session(request.cookies.get(auth.COOKIE))
    response = JSONResponse({"ok": True})
    response.delete_cookie(auth.COOKIE, path="/")
    return response


class AccountIn(BaseModel):
    business: str


@app.put("/auth/account")
def update_account(body: AccountIn, user: CurrentUser):
    auth.update_business(user, body.business)
    user.business = body.business.strip()[:80]
    return {"user": _me(user)}


class PasswordIn(BaseModel):
    current: str
    new: str


@app.post("/auth/password")
def change_password(body: PasswordIn, request: Request, user: CurrentUser):
    auth.change_password(user, body.current, body.new, request.cookies.get(auth.COOKIE))
    return {"ok": True}


class DeleteAccountIn(BaseModel):
    password: str


@app.post("/auth/delete-account")
def delete_account(body: DeleteAccountIn, user: CurrentUser):
    if not auth.authenticate(user.email, body.password):
        raise HTTPException(400, "Your password is not right.")
    for scan_id in auth.delete_user(user):
        rc.delete_images(scan_id)
    response = JSONResponse({"ok": True})
    response.delete_cookie(auth.COOKIE, path="/")
    return response


# --------------------------------------------------------------------------- admin (site owner only)

@app.get("/api/admin/users")
def admin_users(admin: AdminUser):
    return {"users": auth.list_users(),
            "rules": {"admin": auth.PasswordRules.for_role("admin").describe(),
                      "user": auth.PasswordRules.for_role("user").describe(),
                      "email_domains": auth.user_email_domains(),
                      "signups_open": auth.signups_open()}}


def _other_user(user_id: str, admin: auth.User) -> auth.User:
    target = auth.get_user(user_id)
    if not target:
        raise HTTPException(404, "Account not found")
    if target.id == admin.id:
        raise HTTPException(400, "Use Account settings to change your own account.")
    return target


@app.post("/api/admin/users/{user_id}/reset-password")
def admin_reset_password(user_id: str, admin: AdminUser):
    target = _other_user(user_id, admin)
    password = auth.temporary_password(target.role)
    auth.set_password(target, password)
    return {"email": target.email, "temporary_password": password}


@app.delete("/api/admin/users/{user_id}")
def admin_delete_user(user_id: str, admin: AdminUser):
    target = _other_user(user_id, admin)
    for scan_id in auth.delete_user(target):
        rc.delete_images(scan_id)
    return {"ok": True, "email": target.email}


# --------------------------------------------------------------------------- scans (always filtered by account)

def _scan_or_404(scan_id: str, user: auth.User) -> store.Scan:
    scan = store.get(scan_id, user.id)
    if not scan:
        raise HTTPException(404, "Scan not found")
    return scan


def _receipt_rows(scan: store.Scan) -> list[dict]:
    ds = scan.dataset
    matches = rc.match_receipts(ds)
    problems = {}
    for i in scan.issues:
        if i.check == "receipt" and i.status == "open" and i.fix.params.get("receipt_id"):
            problems[i.fix.params["receipt_id"]] = {"issue_id": i.id, "kind": i.fix.params.get("kind", "")}
    rows = []
    for r in sorted(ds.receipts, key=lambda r: (r.date, r.created_at), reverse=True):
        t = ds.find_txn(matches[r.id]) if r.id in matches else None
        rows.append({**r.to_dict(), "has_image": bool(r.image),
                     "matched": {"id": t.id, "date": t.date.isoformat(), "description": t.description,
                                 "amount": t.amount} if t else None,
                     "problem": problems.get(r.id)})
    return rows


def _payload(scan: store.Scan) -> dict:
    ds = scan.dataset
    issues = []
    for i in scan.issues:
        d = i.to_dict()
        d["month"] = cleanup.issue_month(ds, i)
        issues.append(d)
    return {"id": scan.id, "name": scan.name, "created_at": scan.created_at,
            "summary": summarize(ds, scan.issues),
            "issues": issues, "audit": scan.audit, "chat": scan.chat,
            "receipts": _receipt_rows(scan),
            "categories": rc.known_categories(ds),
            "months": cleanup.months_overview(ds, scan.issues, scan.closes),
            "receipt_reader": rc.reader_status(),
            "llm": {"configured": llm.is_configured(), "model": llm.config()["model"]}}


def _refresh(scan: store.Scan, note: str) -> None:
    """Re-run the checks on the current data. Rejected issues stay rejected, handled reviews stay handled."""
    kept = {(i.check, tuple(i.records)): i.status for i in scan.issues
            if i.status == "rejected" or (i.status == "approved" and i.fix.action == "review")}
    scan.issues = run_all(scan.dataset)
    for i in scan.issues:
        i.status = kept.get((i.check, tuple(i.records)), i.status)
    scan.audit.append({"time": now_iso(), "issue_id": "", "decision": "rescan",
                       "note": f"{note}: {sum(i.status == 'open' for i in scan.issues)} open issues"})


@app.get("/api/scans")
def list_scans(user: CurrentUser):
    return store.list_scans(user.id)


async def _read(f: UploadFile | None) -> str | None:
    if f is None or not f.filename:
        return None
    data = await f.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, f"{f.filename} is larger than 5 MB")
    return data.decode("utf-8-sig", errors="replace")


@app.post("/api/scans")
async def create_scan(user: CurrentUser, name: str = Form("My business"), bank: UploadFile | None = File(None),
                      ledger: UploadFile | None = File(None), invoices: UploadFile | None = File(None)):
    try:
        ds = load_csvs(await _read(bank), await _read(ledger), await _read(invoices))
    except ImportError_ as e:
        raise HTTPException(400, str(e))
    scan = store.create(user.id, name.strip()[:80] or user.business, now_iso(), ds, run_all(ds))
    return _payload(scan)


@app.post("/api/scans/sample")
def create_sample_scan(user: CurrentUser):
    read = lambda n: (SAMPLE_DIR / n).read_text()
    ds = load_csvs(read("bank.csv"), read("ledger.csv"), read("invoices.csv"))
    scan = store.create(user.id, "Sample: Bright Bean Coffee Co.", now_iso(), ds, run_all(ds))
    return _payload(scan)


@app.get("/api/scans/{scan_id}")
def get_scan(user: CurrentUser, scan_id: str):
    return _payload(_scan_or_404(scan_id, user))


@app.delete("/api/scans/{scan_id}")
def delete_scan(user: CurrentUser, scan_id: str):
    if not store.delete(scan_id, user.id):
        raise HTTPException(404, "Scan not found")
    rc.delete_images(scan_id)
    return {"ok": True}


class Decision(BaseModel):
    decision: Literal["approve", "reject"]


def _decide(scan: store.Scan, issue_id: str, decision: str) -> None:
    issue = scan.issue(issue_id)
    if not issue:
        raise HTTPException(404, "Issue not found")
    if issue.status != "open":
        raise HTTPException(409, f"Issue already {issue.status}")
    if decision == "approve":
        month = cleanup.issue_month(scan.dataset, issue)
        if month in scan.closes and issue.fix.action != "review":
            raise HTTPException(409, f"{month} is closed. Reopen the month in Monthly cleanup to change it.")
        receipt = scan.dataset.find_receipt(issue.fix.params.get("receipt_id", ""))
        try:
            note = apply_fix(scan.dataset, issue)
        except FixError as e:
            raise HTTPException(409, str(e))
        if issue.fix.action == "delete_receipt" and receipt:
            rc.delete_images(scan.id, receipt)
        issue.status = "approved"
    else:
        note = f"Rejected proposed fix: {issue.fix.summary}"
        issue.status = "rejected"
    scan.audit.append({"time": now_iso(), "issue_id": issue.id, "decision": decision, "note": note})


@app.post("/api/scans/{scan_id}/issues/{issue_id}/decision")
def decide(user: CurrentUser, scan_id: str, issue_id: str, body: Decision):
    scan = _scan_or_404(scan_id, user)
    _decide(scan, issue_id, body.decision)
    store.save(scan)
    return _payload(scan)


class BulkDecision(BaseModel):
    issue_ids: list[str]
    decision: Literal["approve", "reject"]


@app.post("/api/scans/{scan_id}/bulk-decision")
def bulk_decide(user: CurrentUser, scan_id: str, body: BulkDecision):
    """Approve or reject several proposed fixes at once (e.g. every suggested category for a month)."""
    scan = _scan_or_404(scan_id, user)
    for issue_id in body.issue_ids[:500]:
        issue = scan.issue(issue_id)
        if issue and issue.status == "open":
            _decide(scan, issue_id, body.decision)
    store.save(scan)
    return _payload(scan)


@app.post("/api/scans/{scan_id}/rescan")
def rescan(user: CurrentUser, scan_id: str):
    """Re-run the checks on the corrected data. Previously rejected issues stay rejected."""
    scan = _scan_or_404(scan_id, user)
    _refresh(scan, "Re-ran checks")
    store.save(scan)
    return _payload(scan)


# --------------------------------------------------------------------------- expense tracker

def _receipt_or_404(scan: store.Scan, receipt_id: str) -> Receipt:
    r = scan.dataset.find_receipt(receipt_id)
    if not r:
        raise HTTPException(404, "Receipt not found")
    return r


@app.post("/api/scans/{scan_id}/receipts")
async def upload_receipt(user: CurrentUser, scan_id: str, file: UploadFile = File(...), link_txn: str = Form("")):
    """Save a receipt photo, read it with the free AI (or OCR), file it as an expense and re-run the checks."""
    scan = _scan_or_404(scan_id, user)
    data = await file.read(rc.MAX_IMAGE + 1)
    try:
        rc.image_kind(data)
        rid = rc.new_receipt_id()
        fields, read_by = await rc.read_receipt(data, rc.known_categories(scan.dataset))
        image = rc.save_image(scan.id, rid, data)
    except rc.ReceiptError as e:
        raise HTTPException(400, str(e))
    linked = scan.dataset.find_txn(link_txn) if link_txn else None
    receipt_date = rc._date(fields.get("date")) or (linked.date if linked else date.today())
    total = fields.get("total") or (abs(linked.amount) if linked else 0.0)
    vendor = fields.get("vendor") or (linked.description if linked else "")
    category = fields.get("category") or (linked.category if linked else "")
    if not category and vendor:  # learn from how this vendor is filed in the books, else keyword rules
        category, _ = suggest_category(
            Transaction(id="", date=receipt_date, description=vendor, amount=-abs(total or 1), source="receipt"),
            category_history(rc.books(scan.dataset)))
    receipt = Receipt(id=rid, date=receipt_date, vendor=vendor,
                      total=total, tax=fields.get("tax") or 0.0, category=category or "",
                      payment=fields.get("payment") or "", image=image, read_by=read_by, needs_review=True,
                      txn_id=linked.id if linked else "", created_at=now_iso())
    scan.dataset.receipts.append(receipt)
    how = {"ai": "read by AI", "ocr": "read by OCR", "manual": "could not be read, needs details"}[read_by]
    _refresh(scan, f"Added receipt {rid} ({how})")
    store.save(scan)
    return {**_payload(scan), "receipt_id": rid}


class ReceiptIn(BaseModel):
    date: date
    vendor: str
    total: float
    tax: float = 0.0
    category: str = ""
    payment: str = ""
    notes: str = ""
    txn_id: str = ""


def _apply_fields(r: Receipt, body: ReceiptIn) -> None:
    if body.total <= 0:
        raise HTTPException(400, "The total must be more than zero")
    r.date, r.vendor, r.total = body.date, body.vendor.strip()[:80], round(body.total, 2)
    r.tax, r.category = round(abs(body.tax), 2), body.category.strip()[:60]
    r.payment, r.notes, r.txn_id = body.payment.strip()[:40], body.notes.strip()[:500], body.txn_id.strip()
    r.needs_review = False


@app.post("/api/scans/{scan_id}/receipts/manual")
def add_manual_expense(user: CurrentUser, scan_id: str, body: ReceiptIn):
    """Add an expense without a photo (e.g. a cash payment where the receipt was lost)."""
    scan = _scan_or_404(scan_id, user)
    r = Receipt(id=rc.new_receipt_id(), date=body.date, vendor="", total=0, created_at=now_iso())
    _apply_fields(r, body)
    scan.dataset.receipts.append(r)
    _refresh(scan, f"Added expense {r.id} by hand")
    store.save(scan)
    return {**_payload(scan), "receipt_id": r.id}


@app.put("/api/scans/{scan_id}/receipts/{receipt_id}")
def update_receipt(user: CurrentUser, scan_id: str, receipt_id: str, body: ReceiptIn):
    scan = _scan_or_404(scan_id, user)
    _apply_fields(_receipt_or_404(scan, receipt_id), body)
    _refresh(scan, f"Updated receipt {receipt_id}")
    store.save(scan)
    return _payload(scan)


@app.delete("/api/scans/{scan_id}/receipts/{receipt_id}")
def delete_receipt(user: CurrentUser, scan_id: str, receipt_id: str):
    scan = _scan_or_404(scan_id, user)
    r = _receipt_or_404(scan, receipt_id)
    scan.dataset.receipts.remove(r)
    rc.delete_images(scan.id, r)
    _refresh(scan, f"Deleted receipt {receipt_id}")
    store.save(scan)
    return _payload(scan)


@app.get("/api/scans/{scan_id}/receipts/{receipt_id}/image")
def receipt_image(user: CurrentUser, scan_id: str, receipt_id: str):
    scan = _scan_or_404(scan_id, user)
    path = rc.image_path(scan.id, _receipt_or_404(scan, receipt_id))
    if not path:
        raise HTTPException(404, "No photo for this receipt")
    return FileResponse(path, headers={"Cache-Control": "private, max-age=86400"})


# --------------------------------------------------------------------------- monthly cleanup

def _month_or_404(scan: store.Scan, month: str) -> str:
    if month not in cleanup.months(scan.dataset):
        raise HTTPException(404, "No transactions in that month")
    return month


@app.get("/api/scans/{scan_id}/months/{month}")
def month_detail(user: CurrentUser, scan_id: str, month: str):
    scan = _scan_or_404(scan_id, user)
    _month_or_404(scan, month)
    close = scan.closes.get(month)
    return {"report": cleanup.month_report(scan.dataset, scan.issues, month),
            "closed": bool(close), "closed_at": close["closed_at"] if close else None,
            "closed_report": close["report"] if close else None}


@app.post("/api/scans/{scan_id}/months/{month}/close")
def close_month(user: CurrentUser, scan_id: str, month: str):
    scan = _scan_or_404(scan_id, user)
    _month_or_404(scan, month)
    if month in scan.closes:
        raise HTTPException(409, f"{month} is already closed")
    report = cleanup.month_report(scan.dataset, scan.issues, month)
    scan.closes[month] = {"closed_at": now_iso(), "report": report}
    scan.audit.append({"time": now_iso(), "issue_id": "", "decision": "close",
                       "note": f"Closed {report['label']}: net {report['net_profit']:,.2f}, "
                               f"{report['open_issues']} item(s) carried forward"})
    store.save(scan)
    return _payload(scan)


@app.post("/api/scans/{scan_id}/months/{month}/reopen")
def reopen_month(user: CurrentUser, scan_id: str, month: str):
    scan = _scan_or_404(scan_id, user)
    if scan.closes.pop(month, None) is None:
        raise HTTPException(409, f"{month} is not closed")
    scan.audit.append({"time": now_iso(), "issue_id": "", "decision": "reopen", "note": f"Reopened {month}"})
    store.save(scan)
    return _payload(scan)


@app.get("/api/scans/{scan_id}/months/{month}/report", response_class=HTMLResponse)
def month_report_page(user: CurrentUser, scan_id: str, month: str):
    """A printable month-end summary (use the browser's Print > Save as PDF)."""
    scan = _scan_or_404(scan_id, user)
    _month_or_404(scan, month)
    close = scan.closes.get(month)
    report = close["report"] if close else cleanup.month_report(scan.dataset, scan.issues, month)
    return HTMLResponse(render_report(scan.name, report, close["closed_at"] if close else None))


def render_report(business: str, r: dict, closed_at: str | None) -> str:
    e = html.escape
    m = lambda x: f"${x:,.2f}" if x >= 0 else f"-${-x:,.2f}"
    rows = lambda items: "".join(f"<tr><td>{e(i['category'])}</td><td class=n>{m(i['amount'])}</td></tr>" for i in items) \
        or "<tr><td colspan=2 class=muted>None</td></tr>"
    rec = r["receipts"]
    coverage = f"{rec['coverage_pct']}%" if rec["coverage_pct"] is not None else "n/a"
    b = r["bank"]
    recon = ("" if b["unmatched_bank_lines"] is None else
             f"<li>{b['unmatched_bank_lines']} bank line(s) not in the books, "
             f"{b['unmatched_book_entries']} book entr(ies) not in the bank</li>")
    carried = "".join(f"<li>{e(i['title'])} <span class=muted>({e(i['severity'])})</span></li>"
                      for i in r["carried_forward"]) or "<li>Nothing. Every item was handled.</li>"
    status = f"Closed {e(closed_at[:10])}" if closed_at else "Draft (month not closed yet)"
    inv = r["invoices"]
    return f"""<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>{e(business)} | {e(r['label'])} close</title>
<style>body{{font:15px/1.5 system-ui,sans-serif;max-width:780px;margin:2rem auto;padding:0 1rem;color:#191919;background:#fff}}
h1{{margin:0}}.muted{{color:#666}}table{{width:100%;border-collapse:collapse;margin:.5rem 0 1.25rem}}
td,th{{padding:.35rem .4rem;border-bottom:1px solid #e3e3e0;text-align:left}}.n{{text-align:right;font-variant-numeric:tabular-nums}}
.tot td{{font-weight:700;border-top:2px solid #191919}}.grid{{display:grid;grid-template-columns:repeat(3,1fr);gap:.75rem;margin:1rem 0}}
.box{{border:1px solid #e3e3e0;border-radius:8px;padding:.6rem .8rem}}.big{{font-size:1.4rem;font-weight:700}}
@media print{{button{{display:none}}}}</style></head><body>
<p class=muted>{e(business)} &middot; Month-end bookkeeping summary &middot; {status}</p>
<h1>{e(r['label'])}</h1>
<div class=grid><div class=box><div class=muted>Income</div><div class=big>{m(r['total_income'])}</div></div>
<div class=box><div class=muted>Expenses</div><div class=big>{m(r['total_expenses'])}</div></div>
<div class=box><div class=muted>Net profit</div><div class=big>{m(r['net_profit'])}</div></div></div>
<h2>Profit and loss</h2>
<table><tr><th>Income</th><th class=n>Amount</th></tr>{rows(r['income'])}
<tr class=tot><td>Total income</td><td class=n>{m(r['total_income'])}</td></tr></table>
<table><tr><th>Expenses</th><th class=n>Amount</th></tr>{rows(r['expenses'])}
<tr class=tot><td>Total expenses</td><td class=n>{m(r['total_expenses'])}</td></tr></table>
<h2>Cleanup checklist</h2><ul>
<li>{r['transactions']} transactions, {r['categorized_pct']}% categorized</li>
<li>Bank: {m(b['money_in'])} in, {m(b['money_out'])} out across {b['lines']} line(s)</li>{recon}
<li>Receipts on file for {rec['expenses_with_receipt']} of {rec['expenses_needing_receipt']} expenses of $75 or more ({coverage})</li>
<li>Invoices: {inv['issued']} issued ({m(inv['issued_amount'])}), {m(inv['collected_amount'])} collected, {m(inv['outstanding_at_month_end'])} still owed at month end</li>
<li>{r['fixed']} fix(es) approved, {r['dismissed']} dismissed</li></ul>
<h2>Carried forward</h2><ul>{carried}</ul>
<p class=muted>Prepared by Ledger Checkup. This summary is based on the files uploaded and the fixes approved; it is not an audit or tax advice.</p>
<button onclick="print()">Print or save as PDF</button></body></html>"""


@app.get("/api/scans/{scan_id}/export/{kind}")
def export(user: CurrentUser, scan_id: str, kind: Literal["bank", "ledger", "invoices", "audit", "receipts"]):
    scan = _scan_or_404(scan_id, user)
    return PlainTextResponse(export_csv(scan.dataset, kind, scan.audit), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{kind}-corrected.csv"'})


class ChatIn(BaseModel):
    message: str
    month: str = ""  # the month open in Monthly cleanup, so the assistant can talk about it


@app.post("/api/scans/{scan_id}/chat")
async def chat(user: CurrentUser, scan_id: str, body: ChatIn):
    scan = _scan_or_404(scan_id, user)
    message = body.message.strip()[:2000]
    if not message:
        raise HTTPException(400, "Empty message")
    context = {**summarize(scan.dataset, scan.issues),
               "months": cleanup.months_overview(scan.dataset, scan.issues, scan.closes),
               "closed_month_reports": {m: c["report"] for m, c in list(scan.closes.items())[-3:]}}
    month = body.month if body.month in cleanup.months(scan.dataset) else ""
    if month:
        context["month_in_cleanup"] = cleanup.month_report(scan.dataset, scan.issues, month)
    answer = await llm.chat(message, scan.chat, context, scan.issues)
    scan.chat += [{"role": "user", "content": message}, {"role": "assistant", "content": answer}]
    scan.chat = scan.chat[-40:]
    store.save(scan)
    return JSONResponse({"answer": answer, "chat": scan.chat})
