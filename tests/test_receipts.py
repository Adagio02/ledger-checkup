from datetime import date

from app import receipts as rc
from app.checks import run_all
from app.fixes import apply_fix
from app.models import Dataset, Receipt, Transaction
from tests.test_checks import sample


def t(id, d, desc, amt, src="ledger", cat=""):
    return Transaction(id=id, date=date.fromisoformat(d), description=desc, amount=amt, source=src, category=cat)


def r(id, d, vendor, total, **kw):
    return Receipt(id=id, date=date.fromisoformat(d), vendor=vendor, total=total, created_at=id, **kw)


RECEIPT_TEXT = """STAPLES
Store 0442  Springfield
08/19/2026  10:42 AM
Copy paper        49.99
Toner             29.99
SUBTOTAL          79.98
SALES TAX          6.49
TOTAL            $86.47
VISA ****1234     86.47
Thank you for shopping!
"""


def test_parse_receipt_text():
    got = rc.parse_receipt_text(RECEIPT_TEXT)
    assert got["vendor"] == "STAPLES"
    assert got["date"] == "2026-08-19"
    assert got["total"] == 86.47
    assert got["tax"] == 6.49
    assert got["payment"] == "Card"


def test_no_receipts_means_no_receipt_issues():
    # Businesses that haven't started using the expense tracker get exactly the old results.
    issues = run_all(sample())
    assert not [i for i in issues if i.check == "receipt"]
    assert len(issues) == 16


def test_receipt_matches_books_and_fills_uncategorized():
    ds = sample()
    ds.receipts.append(r("R-1", "2026-08-19", "Staples", 86.47, category="Office Supplies"))
    assert rc.match_receipts(ds) == {"R-1": "L-82"}
    issues = run_all(ds)
    unc = next(i for i in issues if i.check == "uncategorized" and i.records == ["L-82"])
    assert unc.fix.params["category"] == "Office Supplies"
    assert "receipt" in unc.explanation
    # Missing-receipt reminders start from the month the owner began tracking, skip rent/payroll
    missing = [i for i in issues if i.fix.params.get("kind") == "missing_receipt"]
    assert missing and all(ds.find_txn(i.records[0]).date >= date(2026, 8, 1) for i in missing)
    titles = " ".join(i.title for i in missing)
    assert "RENT" not in titles and "PAYROLL" not in titles and "STAPLES" not in titles
    assert "SYSCO" in titles


def test_unrecorded_cash_receipt_is_added_to_ledger():
    ds = Dataset(bank=[t("b1", "2026-03-02", "SHELL OIL", -60, "bank")],
                 ledger=[t("l1", "2026-03-02", "SHELL OIL", -60, cat="Vehicle & Fuel")],
                 receipts=[r("R-1", "2026-03-05", "Ace Hardware", 42.18, category="Repairs & Maintenance",
                             payment="Cash")])
    issue = next(i for i in run_all(ds) if i.check == "receipt")
    assert issue.fix.action == "add_receipt_to_ledger"
    apply_fix(ds, issue)
    assert ds.ledger[-1].amount == -42.18 and ds.ledger[-1].category == "Repairs & Maintenance"
    # Paid in cash, so it isn't flagged as "missing from the bank" afterwards
    assert not [i for i in run_all(ds) if i.check in ("receipt", "unreconciled")]


def test_amount_mismatch_typo_vs_tip():
    typo = Dataset(bank=[t("b1", "2026-03-02", "CITY PRINT SHOP", -152.00, "bank")],
                   ledger=[t("l1", "2026-03-02", "CITY PRINT SHOP", -125.00, cat="Printing")],
                   receipts=[r("R-1", "2026-03-02", "City Print Shop", 152.00)])
    issue = next(i for i in run_all(typo) if i.check == "receipt")
    assert issue.fix.action == "set_amount"
    apply_fix(typo, issue)
    assert typo.ledger[0].amount == -152.0

    tip = Dataset(bank=[t("b1", "2026-03-02", "LUIGIS TRATTORIA", -58.00, "bank")],
                  ledger=[t("l1", "2026-03-02", "LUIGIS TRATTORIA", -58.00, cat="Meals")],
                  receipts=[r("R-1", "2026-03-02", "Luigi's Trattoria", 48.50)])
    issue = next(i for i in run_all(tip) if i.check == "receipt")
    assert issue.fix.action == "review" and "tip" in issue.explanation


def test_duplicate_receipt():
    ds = Dataset(ledger=[t("l1", "2026-03-02", "OFFICE DEPOT", -99.10, cat="Office Supplies")],
                 receipts=[r("R-1", "2026-03-02", "Office Depot", 99.10), r("R-2", "2026-03-02", "Office Depot", 99.10)])
    issue = next(i for i in run_all(ds) if i.fix.action == "delete_receipt")
    apply_fix(ds, issue)
    assert [x.id for x in ds.receipts] == ["R-1"]
    assert not [i for i in run_all(ds) if i.check == "receipt"]


def test_owner_link_beats_automatic_match():
    ds = Dataset(ledger=[t("l1", "2026-03-02", "HOME DEPOT", -40.00), t("l2", "2026-03-03", "HOME DEPOT", -40.00)],
                 receipts=[r("R-1", "2026-03-02", "Home Depot", 40.00, txn_id="l2")])
    assert rc.match_receipts(ds) == {"R-1": "l2"}
