"""Monthly bookkeeping cleanup: work through one month step by step, then close it.

Steps: categorize -> reconcile -> receipts -> review -> close. Closing a month saves a summary
report and locks the month, so later fixes can't quietly change books you've already signed off.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date

from .checks import UNCATEGORIZED, as_of_date, reconcile
from .models import Dataset, Issue
from . import receipts as rc

STEPS = [
    {"key": "categorize", "label": "Categorize", "checks": ["uncategorized", "miscategorized"],
     "help": "Give every transaction the right category so your profit and tax deductions are accurate."},
    {"key": "reconcile", "label": "Match to bank", "checks": ["duplicate", "unreconciled"],
     "help": "Make sure every bank line is in the books once, and nothing is in the books that never happened."},
    {"key": "receipts", "label": "Receipts", "checks": ["receipt"],
     "help": "Attach receipts to bigger expenses and record receipts that never made it into the books."},
    {"key": "review", "label": "Review", "checks": ["anomaly", "invoice"],
     "help": "Look over unusual amounts and unpaid or overdue invoices."},
]
STEP_FOR_CHECK = {c: s["key"] for s in STEPS for c in s["checks"]}


def month_of(d: date) -> str:
    return d.strftime("%Y-%m")


def months(ds: Dataset) -> list[str]:
    found = {month_of(t.date) for t in ds.bank + ds.ledger} | {month_of(r.date) for r in ds.receipts}
    return sorted(found)


def issue_month(ds: Dataset, issue: Issue) -> str:
    """The month an issue belongs to, so the monthly cleanup can show it in the right place."""
    found = None
    if issue.check == "invoice" and issue.title.startswith("Overdue"):
        found = month_of(as_of_date(ds))  # being overdue is a problem *now*
    for rec in issue.records:
        if found:
            break
        if t := ds.find_txn(rec):
            found = month_of(t.date)
        elif r := ds.find_receipt(rec):
            found = month_of(r.date)
        else:
            inv = next((i for i in ds.invoices if i.number == rec), None)
            if inv:
                found = month_of(inv.issue_date)
    found = found or month_of(as_of_date(ds))  # e.g. a gap in invoice numbers
    all_months = months(ds)
    if all_months:  # keep it inside the months the owner can actually open
        found = min(max(found, all_months[0]), all_months[-1])
    return found


def _in_month(d: date | None, month: str) -> bool:
    return d is not None and month_of(d) == month


def month_report(ds: Dataset, issues: list[Issue], month: str) -> dict:
    books = rc.books(ds)
    txns = [t for t in books if _in_month(t.date, month)]
    income: dict[str, float] = defaultdict(float)
    expenses: dict[str, float] = defaultdict(float)
    for t in txns:
        cat = t.category.strip() or "Uncategorized"
        (income if t.amount > 0 else expenses)[cat] += abs(t.amount)
    total_in, total_out = sum(income.values()), sum(expenses.values())

    bank = [t for t in ds.bank if _in_month(t.date, month)]
    bank_in = sum(t.amount for t in bank if t.amount > 0)
    bank_out = -sum(t.amount for t in bank if t.amount < 0)
    unmatched_bank = unmatched_books = None
    if ds.bank and ds.ledger:
        ub, ul = reconcile(ds)
        unmatched_bank = sum(1 for t in ub if _in_month(t.date, month))
        unmatched_books = sum(1 for t in ul if _in_month(t.date, month))

    matched = set(rc.match_receipts(ds).values())
    needing = [t for t in txns if rc.needs_receipt(t)]
    with_receipt = [t for t in needing if t.id in matched]

    month_issues = [i for i in issues if issue_month(ds, i) == month]
    open_issues = [i for i in month_issues if i.status == "open"]
    steps = []
    for s in STEPS:
        mine = [i for i in month_issues if STEP_FOR_CHECK.get(i.check) == s["key"]]
        steps.append({"key": s["key"], "label": s["label"], "help": s["help"],
                      "open": sum(i.status == "open" for i in mine),
                      "fixed": sum(i.status == "approved" for i in mine),
                      "dismissed": sum(i.status == "rejected" for i in mine),
                      "bulk_fixable": sum(i.status == "open" and i.fix.action == "set_category" for i in mine)})

    invoiced = [i for i in ds.invoices if _in_month(i.issue_date, month)]
    collected = [i for i in ds.invoices if _in_month(i.paid_date, month)]
    month_end = max((t.date for t in txns), default=None)
    outstanding = [i for i in ds.invoices if month_end and i.issue_date <= month_end
                   and (i.status != "paid" or (i.paid_date and i.paid_date > month_end))]

    uncategorized = sum(1 for t in txns if t.category.strip().lower() in UNCATEGORIZED)
    return {
        "month": month,
        "label": date.fromisoformat(month + "-01").strftime("%B %Y"),
        "transactions": len(txns),
        "categorized_pct": round(100 * (len(txns) - uncategorized) / len(txns)) if txns else 100,
        "income": [{"category": c, "amount": round(a, 2)} for c, a in sorted(income.items(), key=lambda x: -x[1])],
        "expenses": [{"category": c, "amount": round(a, 2)} for c, a in sorted(expenses.items(), key=lambda x: -x[1])],
        "total_income": round(total_in, 2),
        "total_expenses": round(total_out, 2),
        "net_profit": round(total_in - total_out, 2),
        "bank": {"money_in": round(bank_in, 2), "money_out": round(bank_out, 2), "lines": len(bank),
                 "unmatched_bank_lines": unmatched_bank, "unmatched_book_entries": unmatched_books},
        "receipts": {"in_month": sum(1 for r in ds.receipts if _in_month(r.date, month)),
                     "expenses_needing_receipt": len(needing), "expenses_with_receipt": len(with_receipt),
                     "coverage_pct": round(100 * len(with_receipt) / len(needing)) if needing else None},
        "invoices": {"issued": len(invoiced), "issued_amount": round(sum(i.amount for i in invoiced), 2),
                     "collected_amount": round(sum(i.amount for i in collected), 2),
                     "outstanding_at_month_end": round(sum(i.amount for i in outstanding), 2)},
        "steps": steps,
        "open_issues": len(open_issues),
        "fixed": sum(i.status == "approved" for i in month_issues),
        "dismissed": sum(i.status == "rejected" for i in month_issues),
        "carried_forward": [{"id": i.id, "title": i.title, "severity": i.severity} for i in open_issues],
        "ready_to_close": not any(i.severity in ("critical", "serious") for i in open_issues),
    }


def months_overview(ds: Dataset, issues: list[Issue], closes: dict) -> list[dict]:
    counts: dict[str, int] = defaultdict(int)
    for i in issues:
        if i.status == "open":
            counts[issue_month(ds, i)] += 1
    return [{"month": m, "label": date.fromisoformat(m + "-01").strftime("%b %Y"), "open_issues": counts.get(m, 0),
             "closed": m in closes, "closed_at": closes.get(m, {}).get("closed_at")} for m in months(ds)]
