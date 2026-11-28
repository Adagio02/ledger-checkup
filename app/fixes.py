"""Apply owner-approved fixes and export the corrected books."""
from __future__ import annotations

import csv
import io
from datetime import date, datetime, timezone

from .models import Dataset, Issue, Transaction


class FixError(ValueError):
    pass


def apply_fix(ds: Dataset, issue: Issue) -> str:
    """Apply an approved fix to the dataset in place. Returns a human-readable audit note."""
    fix, p = issue.fix, issue.fix.params
    if fix.action == "review":
        return f"Marked reviewed: {fix.summary}"

    if fix.action == "delete_transaction":
        for lst in (ds.bank, ds.ledger):
            for t in lst:
                if t.id == p["txn_id"]:
                    lst.remove(t)
                    return f"Deleted {t.source} transaction {t.id} ({t.date}, {t.description}, {t.amount:.2f})"
        raise FixError(f"Transaction {p['txn_id']} no longer exists")

    if fix.action == "set_category":
        t = ds.find_txn(p["txn_id"])
        if not t:
            raise FixError(f"Transaction {p['txn_id']} no longer exists")
        old, t.category = t.category, p["category"]
        return f"Changed category of {t.id} from '{old or 'none'}' to '{t.category}'"

    if fix.action == "add_ledger_entry":
        b = ds.find_txn(p["txn_id"])
        if not b:
            raise FixError(f"Transaction {p['txn_id']} no longer exists")
        new = Transaction(id=f"L-from-{b.id}", date=b.date, description=b.description, amount=b.amount,
                          source="ledger", category=p.get("category", "Uncategorized"), account=b.account)
        if ds.find_txn(new.id):
            raise FixError("Ledger entry already added")
        ds.ledger.append(new)
        return f"Added ledger entry {new.id} ({new.date}, {new.description}, {new.amount:.2f}, {new.category})"

    if fix.action == "mark_invoice_paid":
        for inv in ds.invoices:
            if inv.number == p["invoice"] and inv.status != "paid":
                inv.status, inv.paid_date = "paid", date.fromisoformat(p["paid_date"])
                return f"Marked invoice {inv.number} paid on {inv.paid_date}"
        raise FixError(f"Invoice {p['invoice']} not found or already paid")

    if fix.action == "add_receipt_to_ledger":
        r = ds.find_receipt(p["receipt_id"])
        if not r:
            raise FixError(f"Receipt {p['receipt_id']} no longer exists")
        new = Transaction(id=f"L-rcpt-{r.id}", date=r.date, description=r.vendor or "Receipt", amount=-abs(r.total),
                          source="ledger", category=p.get("category") or r.category or "Uncategorized",
                          account=receipt_account(r.payment))
        if ds.find_txn(new.id):
            raise FixError("This receipt is already in the ledger")
        ds.ledger.append(new)
        r.txn_id = new.id
        return (f"Added ledger entry {new.id} from receipt {r.id} ({new.date}, {new.description}, "
                f"{new.amount:.2f}, {new.category})")

    if fix.action == "set_amount":
        t = ds.find_txn(p["txn_id"])
        if not t:
            raise FixError(f"Transaction {p['txn_id']} no longer exists")
        old, t.amount = t.amount, round(float(p["amount"]), 2)
        if p.get("receipt_id") and (r := ds.find_receipt(p["receipt_id"])):
            r.txn_id = t.id
        return f"Changed amount of {t.id} ({t.description}) from {old:.2f} to {t.amount:.2f} to match the receipt"

    if fix.action == "delete_receipt":
        r = ds.find_receipt(p["receipt_id"])
        if not r:
            raise FixError(f"Receipt {p['receipt_id']} no longer exists")
        ds.receipts.remove(r)
        return f"Removed duplicate receipt {r.id} ({r.date}, {r.vendor}, {r.total:.2f})"

    raise FixError(f"Unknown fix action {fix.action}")


def receipt_account(payment: str) -> str:
    p = (payment or "").lower()
    if "cash" in p:
        return "Cash (receipt)"
    if "personal" in p:
        return "Owner paid, personal card (reimburse)"
    return "Business card (receipt)"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _csv(rows: list[dict], fields: list[str]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


def export_csv(ds: Dataset, kind: str, audit: list[dict] | None = None) -> str:
    if kind in ("bank", "ledger"):
        rows = [t.to_dict() for t in sorted(getattr(ds, kind), key=lambda t: t.date)]
        return _csv(rows, ["id", "date", "description", "amount", "category", "account"])
    if kind == "invoices":
        return _csv([i.to_dict() for i in ds.invoices],
                    ["number", "customer", "issue_date", "due_date", "amount", "status", "paid_date"])
    if kind == "receipts":
        from .receipts import match_receipts
        matches = match_receipts(ds)
        rows = [{**r.to_dict(), "matched_to": matches.get(r.id, "")} for r in sorted(ds.receipts, key=lambda r: r.date)]
        return _csv(rows, ["id", "date", "vendor", "total", "tax", "category", "payment", "notes", "matched_to", "read_by"])
    if kind == "audit":
        return _csv(audit or [], ["time", "issue_id", "decision", "note"])
    raise FixError(f"Unknown export {kind}")
