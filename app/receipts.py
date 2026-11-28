"""Expense tracker: read receipt photos, store them, and match them to the books.

Reading a receipt tries, in order:
  1. the free vision LLM (any OpenAI-compatible API that accepts images; Groq's free tier by default),
  2. Tesseract OCR running on the server (free, offline, nothing leaves the machine),
  3. nothing: the owner types the details in.
Whatever is read is saved with ``needs_review=True`` so the owner confirms it before relying on it.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from datetime import date, datetime
from pathlib import Path

import httpx

from .models import Dataset, Receipt, Transaction

MAX_IMAGE = 8 * 1024 * 1024
IMAGE_TYPES = {b"\xff\xd8\xff": "jpg", b"\x89PNG": "png", b"RIFF": "webp"}

DEFAULT_CATEGORIES = [
    "Materials & Supplies", "Office Supplies", "Meals", "Travel", "Vehicle & Fuel", "Software & Subscriptions",
    "Advertising & Marketing", "Utilities & Telecom", "Equipment", "Professional Services", "Shipping & Postage",
    "Repairs & Maintenance", "Insurance", "Other",
]

# Expenses that normally come with a statement instead of a receipt.
NO_RECEIPT_NEEDED = {"payroll", "taxes", "rent", "loan payments", "loan payment", "bank fees", "transfer",
                     "transfers", "owner draw", "owner's draw", "owner draws", "equity", "sales", "refunds",
                     "interest", "merchant fees", "utilities & telecom", "utilities", "insurance"}
RECEIPT_THRESHOLD = 75.0  # the IRS expects documentation for business expenses of $75 or more


class ReceiptError(ValueError):
    pass


# --------------------------------------------------------------------------- image storage

def receipts_dir(scan_id: str) -> Path:
    db_path = os.environ.get("DB_PATH", "data/ledger_checkup.db")
    return Path(os.path.dirname(db_path) or ".") / "receipts" / re.sub(r"[^a-zA-Z0-9]", "", scan_id)


def image_kind(data: bytes) -> str:
    for magic, ext in IMAGE_TYPES.items():
        if data.startswith(magic) and (ext != "webp" or data[8:12] == b"WEBP"):
            return ext
    raise ReceiptError("Please upload a photo (JPG, PNG or WebP). PDFs and other files aren't supported yet.")


def save_image(scan_id: str, receipt_id: str, data: bytes) -> str:
    if len(data) > MAX_IMAGE:
        raise ReceiptError("That photo is larger than 8 MB")
    ext = image_kind(data)
    folder = receipts_dir(scan_id)
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{receipt_id}.{ext}"
    (folder / name).write_bytes(data)
    return name


def image_path(scan_id: str, receipt: Receipt) -> Path | None:
    if not receipt.image:
        return None
    path = receipts_dir(scan_id) / Path(receipt.image).name
    return path if path.exists() else None


def delete_images(scan_id: str, receipt: Receipt | None = None) -> None:
    if receipt is None:
        shutil.rmtree(receipts_dir(scan_id), ignore_errors=True)
    elif (path := image_path(scan_id, receipt)) is not None:
        path.unlink(missing_ok=True)


def new_receipt_id() -> str:
    return "R-" + uuid.uuid4().hex[:8]


# --------------------------------------------------------------------------- reading

def _num(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        return round(abs(float(re.sub(r"[^0-9.\-]", "", str(value)))), 2)
    except ValueError:
        return None


def _date(value) -> date | None:
    value = str(value or "").strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y", "%m-%d-%y", "%d.%m.%Y", "%b %d, %Y",
                "%b %d %Y", "%B %d, %Y", "%d %b %Y", "%Y/%m/%d"):
        try:
            d = datetime.strptime(value, fmt).date()
            if 2000 <= d.year <= 2100:
                return d
        except ValueError:
            continue
    return None


AMOUNT = r"\$?\s*(\d{1,3}(?:,\d{3})*\.\d{2}|\d+\.\d{2})"
DATE_PATTERNS = [r"\b(\d{4}-\d{2}-\d{2})\b", r"\b(\d{1,2}/\d{1,2}/\d{2,4})\b", r"\b(\d{1,2}-\d{1,2}-\d{2,4})\b",
                 r"\b([A-Z][a-z]{2,8}\.? \d{1,2},? \d{4})\b", r"\b(\d{1,2} [A-Z][a-z]{2} \d{4})\b"]


def parse_receipt_text(text: str) -> dict:
    """Best-effort extraction of vendor, date, total and tax from OCR text."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    vendor = ""
    for ln in lines[:6]:
        letters = sum(c.isalpha() for c in ln)
        if letters >= 3 and letters >= len(ln) * 0.5 and not re.search(r"receipt|invoice|welcome|thank", ln, re.I):
            vendor = re.sub(r"\s{2,}", " ", ln).strip(" -*#")[:60]
            break

    found_date = None
    for pattern in DATE_PATTERNS:
        for m in re.finditer(pattern, text):
            found_date = _date(m.group(1).replace(".", ""))
            if found_date:
                break
        if found_date:
            break

    total = None
    for ln in lines:  # the "total" line that is not a subtotal; the last one wins (after tips)
        if re.search(r"\b(grand\s*total|total|amount\s*due|balance\s*due|total\s*due)\b", ln, re.I) \
                and not re.search(r"sub\s*-?\s*total|total\s*items|total\s*savings|tax", ln, re.I):
            amounts = re.findall(AMOUNT, ln)
            if amounts:
                total = _num(amounts[-1])
    all_amounts = [_num(a) for a in re.findall(AMOUNT, text)]
    if total is None and all_amounts:
        total = max(a for a in all_amounts if a is not None)

    tax = None
    for ln in lines:
        if re.search(r"\b(sales\s*tax|tax|vat|gst|hst)\b", ln, re.I) and not re.search(r"total", ln, re.I):
            amounts = re.findall(AMOUNT, ln)
            if amounts:
                tax = _num(amounts[-1])
    payment = ""
    if re.search(r"\bcash\b", text, re.I):
        payment = "Cash"
    elif re.search(r"visa|mastercard|amex|american express|discover|debit|credit|card", text, re.I):
        payment = "Card"
    return {"vendor": vendor, "date": found_date.isoformat() if found_date else "", "total": total,
            "tax": tax or 0.0, "category": "", "payment": payment}


def ocr_available() -> bool:
    return shutil.which("tesseract") is not None


def ocr_image(data: bytes, psm: int = 6) -> str:
    """Run Tesseract on the image. Returns '' if Tesseract isn't installed or fails."""
    if not ocr_available():
        return ""
    with tempfile.NamedTemporaryFile(suffix="." + image_kind(data)) as f:
        f.write(data)
        f.flush()
        try:
            out = subprocess.run(["tesseract", f.name, "stdout", "--psm", str(psm)], capture_output=True,
                                 timeout=60, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return ""
    return out.stdout.decode("utf-8", errors="replace")


def vision_config() -> dict:
    from .llm import config
    cfg = config()
    default = ("meta-llama/llama-4-scout-17b-16e-instruct" if "groq.com" in cfg["base_url"] else cfg["model"])
    return {**cfg, "model": os.environ.get("VISION_MODEL") or default}


def ai_enabled() -> bool:
    from .llm import is_configured
    return is_configured() and (os.environ.get("RECEIPT_AI") or "on").lower() not in ("off", "0", "false", "no")


VISION_PROMPT = """Read this receipt. Reply with ONLY a JSON object, no other text:
{"vendor": "store or business name", "date": "YYYY-MM-DD", "total": 0.00, "tax": 0.00,
 "category": "one of: %s", "payment": "Cash, Card, or empty if unknown"}
Use the final total actually paid (including tip if written). Use null for anything you cannot read."""


async def read_with_ai(data: bytes, categories: list[str]) -> dict | None:
    cfg = vision_config()
    mime = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}[image_kind(data)]
    url = f"data:{mime};base64," + base64.b64encode(data).decode()
    messages = [{"role": "user", "content": [
        {"type": "text", "text": VISION_PROMPT % ", ".join(categories)},
        {"type": "image_url", "image_url": {"url": url}}]}]
    headers = {"Authorization": f"Bearer {cfg['api_key']}"} if cfg["api_key"] else {}
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            r = await client.post(f"{cfg['base_url']}/chat/completions", headers=headers,
                                  json={"model": cfg["model"], "messages": messages, "temperature": 0})
        r.raise_for_status()
        content = r.json()["choices"][0]["message"]["content"]
        m = re.search(r"\{.*\}", content, re.S)
        raw = json.loads(m.group(0)) if m else None
    except (httpx.HTTPError, KeyError, ValueError, TypeError):
        return None
    if not isinstance(raw, dict):
        return None
    d = _date(raw.get("date"))
    return {"vendor": str(raw.get("vendor") or "")[:60], "date": d.isoformat() if d else "",
            "total": _num(raw.get("total")), "tax": _num(raw.get("tax")) or 0.0,
            "category": str(raw.get("category") or "")[:60], "payment": str(raw.get("payment") or "")[:30]}


async def read_receipt(data: bytes, categories: list[str]) -> tuple[dict, str]:
    """Return (fields, read_by). read_by is 'ai', 'ocr' or 'manual' (nothing could be read)."""
    if ai_enabled():
        fields = await read_with_ai(data, categories)
        if fields and fields.get("total"):
            return fields, "ai"
    best = None
    for psm in (6, 4):  # "one block of text" suits most receipts; "columns" rescues the rest
        text = await asyncio.to_thread(ocr_image, data, psm)  # keep the server responsive
        if not text.strip():
            break
        fields = parse_receipt_text(text)
        if fields.get("total"):
            return fields, "ocr"
        best = best or (fields if fields.get("vendor") else None)
    if best:
        return best, "ocr"
    return {"vendor": "", "date": "", "total": None, "tax": 0.0, "category": "", "payment": ""}, "manual"


def reader_status() -> dict:
    if ai_enabled():
        return {"mode": "ai", "model": vision_config()["model"], "ocr": ocr_available()}
    return {"mode": "ocr" if ocr_available() else "manual", "model": "", "ocr": ocr_available()}


# --------------------------------------------------------------------------- matching

def books(ds: Dataset) -> list[Transaction]:
    return ds.ledger or ds.bank


def _words(text: str) -> set[str]:
    from .checks import STOP_WORDS
    return {w for w in re.sub(r"[^a-z& ]", " ", text.lower()).split() if len(w) > 2 and w not in STOP_WORDS}


def vendor_similar(vendor: str, description: str) -> bool:
    a, b = _words(vendor), _words(description)
    if a & b:
        return True
    # "HOMEDEPOT" vs "Home Depot"
    squash = lambda s: re.sub(r"[^a-z]", "", s.lower())
    va, vb = squash(vendor), squash(description)
    return bool(va) and len(va) >= 4 and (va[:6] in vb or vb[:6] in va)


def _date_ok(r: Receipt, t: Transaction) -> bool:
    # Card charges usually post on the same day or a few days after the purchase.
    return -2 <= (t.date - r.date).days <= 7


def match_receipts(ds: Dataset) -> dict[str, str]:
    """Pair each receipt with at most one expense in the books. Returns {receipt_id: txn_id}."""
    expenses = [t for t in books(ds) if t.amount < 0]
    by_id = {t.id: t for t in expenses}
    matches: dict[str, str] = {}
    used: set[str] = set()
    for r in ds.receipts:  # links the owner made by hand win
        if r.txn_id and r.txn_id in by_id and r.txn_id not in used:
            matches[r.id] = r.txn_id
            used.add(r.txn_id)
    for r in sorted(ds.receipts, key=lambda r: r.date):
        if r.id in matches:
            continue
        candidates = [t for t in expenses if t.id not in used and abs(abs(t.amount) - r.total) < 0.005
                      and _date_ok(r, t)]
        if not candidates:
            continue
        candidates.sort(key=lambda t: (not vendor_similar(r.vendor, t.description), abs((t.date - r.date).days)))
        matches[r.id] = candidates[0].id
        used.add(candidates[0].id)
    return matches


def near_match(ds: Dataset, r: Receipt, taken: set[str]) -> Transaction | None:
    """Same vendor and date, but a different amount (a typo, a tip, or a partial refund)."""
    best = None
    for t in books(ds):
        if t.amount >= 0 or t.id in taken or not _date_ok(r, t) or not vendor_similar(r.vendor, t.description):
            continue
        ratio = abs(t.amount) / r.total if r.total else 0
        if 0.5 <= ratio <= 1.5 and (best is None or abs(abs(t.amount) - r.total) < abs(abs(best.amount) - r.total)):
            best = t
    return best


def needs_receipt(t: Transaction) -> bool:
    return t.amount <= -RECEIPT_THRESHOLD and t.category.strip().lower() not in NO_RECEIPT_NEEDED


def receipt_summary(ds: Dataset) -> dict:
    matches = match_receipts(ds)
    matched_txns = set(matches.values())
    start = tracking_start(ds)
    needing = [t for t in books(ds) if needs_receipt(t) and (start is None or t.date >= start)]
    covered = [t for t in needing if t.id in matched_txns]
    return {
        "count": len(ds.receipts),
        "total": round(sum(r.total for r in ds.receipts), 2),
        "matched": len(matches),
        "unmatched": len(ds.receipts) - len(matches),
        "needs_review": sum(1 for r in ds.receipts if r.needs_review),
        "expenses_needing_receipt": len(needing),
        "expenses_with_receipt": len(covered),
        "coverage_pct": round(100 * len(covered) / len(needing)) if needing else None,
        "tracking_since": start.isoformat() if start else None,
    }


def tracking_start(ds: Dataset) -> date | None:
    """Receipts are only expected from the month the owner started snapping them."""
    if not ds.receipts:
        return None
    first = min(r.date for r in ds.receipts)
    return first.replace(day=1)


def known_categories(ds: Dataset) -> list[str]:
    seen = []
    for c in [t.category for t in books(ds) if t.amount < 0] + [r.category for r in ds.receipts] + DEFAULT_CATEGORIES:
        c = c.strip()
        if c and c.lower() not in {"uncategorized", "ask my accountant", "suspense", ""} and c not in seen:
            seen.append(c)
    return seen
