# Ledger Checkup

**Automated bookkeeping review for small businesses.** Upload bank, ledger and invoice CSVs; Ledger Checkup finds the problems an accountant would look for, explains each one in plain English with its dollar impact, and proposes a fix. **Nothing changes until the owner approves it.** A built-in AI assistant (free LLM tier) walks the owner through the results.

![Dashboard](docs/screenshot.png)

> All data in this repository is synthetic (a fictional coffee shop). No real financial data, credentials or keys are stored here.

## What it checks

| Check | What it catches | Proposed fix |
|---|---|---|
| Duplicate entries | Same payee and amount within a day, in the bank or the ledger | Delete the ledger copy, or ask the vendor to refund a double bank charge |
| Uncategorized | Blank, "Uncategorized", "Ask My Accountant", "Suspense"... | Category learned from the vendor's history, else keyword rules |
| Inconsistent categories | One vendor filed under a different category than its usual one | Recategorize to the majority category |
| Bank vs. books mismatch | Bank lines with no ledger entry and vice versa (amount + date window matching) | Add the missing ledger entry, or review the phantom one |
| Unusual amounts | Robust outliers per category (median/MAD z-score), large round-number payments | Review receipt / confirm it isn't an owner draw |
| Invoice problems | Duplicate invoice numbers, gaps in numbering, overdue invoices, unpaid invoices that match a bank deposit | Mark paid, send reminder, renumber/void |
| Receipts *(once you add receipts)* | Receipts that aren't in the books, receipts whose amount disagrees with the books, the same receipt added twice, and expenses of $75+ with no receipt | Record the receipt in the ledger, correct the amount, remove the copy, or attach the photo |

Every issue gets a severity (critical / serious / warning / info), an explanation of *why it matters*, the money at stake, and a fix. Approved fixes update a working copy of the books, are recorded in an audit log, and can be downloaded as corrected CSVs. Re-running the checks keeps previously rejected items rejected.

## Expense tracker

Snap or upload receipt photos on the **Expenses & receipts** tab (works from a phone browser). Each photo is:

1. **Read automatically**: first by a free vision model on your LLM provider (Groq's free tier by default), and if
   that's unavailable or `RECEIPT_AI=off`, by Tesseract OCR on the server, so no photo ever has to leave it.
   Photos are shrunk in the browser first, which also turns iPhone HEIC photos into JPEG.
2. **Filed as an expense** with vendor, date, total, tax, payment method and a category (learned from how that vendor
   is filed in your books when the reader can't tell). It's marked "needs your check" until you confirm it.
3. **Matched to the books** by amount and date (card charges can post up to a week later), preferring the same vendor.
   You can also attach a photo straight to a specific expense from the "Still missing a receipt" list.
4. **Fed into the checker**: an uncategorized expense with a matching receipt gets the receipt's category as its
   suggested fix, and the Receipts check above runs on every change. Missing receipts are reminders and don't lower
   the health score; they only start from the month you began tracking receipts.

Download all expenses as a CSV expense report. Cash or personal-card receipts recorded in the ledger are tagged so
they aren't flagged as "missing from the bank".

## Monthly cleanup

The **Monthly cleanup** tab turns the checkup into a month-end close, one month at a time:

1. **Categorize**: uncategorized and inconsistent categories (approve all suggestions in one click)
2. **Match to bank**: duplicates and bank-vs-books mismatches
3. **Receipts**: unrecorded receipts, amount differences, missing receipts
4. **Review**: unusual amounts and invoice problems
5. **Close the month**: a profit-and-loss summary, receipt coverage, invoices collected and owed, and anything carried
   forward. Closing saves a snapshot report (printable / save as PDF) and **locks** the month: fixes that would change
   its books are refused until you reopen it. Closes and reopens are recorded in the audit log.

The assistant knows which month you have open, so "walk me through closing October" works.

## Architecture

```
 CSV uploads ──► importers.py ──► Dataset ──► checks.py ──► Issues + proposed Fixes
 (bank, ledger,   (loose column                (6 detectors,     │
  invoices)        matching)                    no side effects)  ▼
                                                        FastAPI (main.py) ◄──► SQLite (store.py)
                                                         │        │
                                    owner approves ──► fixes.py   └──► llm.py ──► any OpenAI-compatible API
                                    (audit log, CSV export)                         (Groq free tier by default,
                                                         │                           Gemini, OpenRouter, Ollama)
                                                         ▼
                                              Dashboard (vanilla JS + Chart.js)
```

- **Backend:** Python 3.12, FastAPI, stdlib `csv`/`statistics` (no pandas, so it runs comfortably on a 1 GB instance).
- **Storage:** SQLite file on the server's disk.
- **Frontend:** a single page with no build step; Chart.js is vendored (MIT).
- **Receipts:** photos are stored next to the database (`data/receipts/`); Tesseract is installed in the Docker image.
- **LLM:** the assistant only receives the scan summary and issue list, never raw uploads. Receipt photos are sent to
  the vision model only for reading (turn that off with `RECEIPT_AI=off`). Without an API key it falls back to a deterministic summary, so the app works fully offline.
- **Importers are pluggable:** add a function that returns a `Dataset` to support QuickBooks, Xero or Plaid.

## Run locally

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env          # optional: add LLM_API_KEY / APP_PASSWORD / ALLOW_SIGNUP
uvicorn app.main:app --reload
# open http://localhost:8000 and click "Try it with sample data"
pytest -q                     # 26 tests
```

Or with Docker: `docker compose up --build` and open http://localhost.

### CSV formats

Column names are matched loosely (e.g. `Date` / `Posted Date`, `Description` / `Memo` / `Payee`, `Amount` or `Debit`+`Credit`). See [`sample_data/`](sample_data/) for examples, and [`scripts/make_sample_data.py`](scripts/make_sample_data.py) for the list of planted problems.

## Free LLM options

Set these in `.env` (never commit it):

| Provider | `LLM_BASE_URL` | Example `LLM_MODEL` | Notes |
|---|---|---|---|
| Groq (default) | `https://api.groq.com/openai/v1` | `llama-3.3-70b-versatile` | Free tier with rate limits; key at console.groq.com |
| Google Gemini | `https://generativelanguage.googleapis.com/v1beta/openai` | `gemini-2.5-flash` | Free tier with rate limits |
| Ollama (self-hosted) | `http://localhost:11434/v1` | `llama3.2` | No key; data never leaves your machine, needs more RAM than a micro instance |

Model names change over time; check the provider's model list if you get an error. Free tiers may use prompts to improve their services, so read the provider's terms before sending real client data.

## Deploy to AWS (free tier)

One EC2 micro instance running Docker, with Caddy in front (automatic HTTPS if you have a domain). Secrets live in **SSM Parameter Store** as encrypted SecureStrings and are read by the instance at boot, so they never touch Git or the CloudFormation template. No SSH port is opened; use SSM Session Manager.

```bash
aws configure                                   # your own AWS account
./deploy/aws/deploy.sh ledger-checkup us-east-1 # prompts for app password + LLM key
# optional overrides: Domain=books.example.com AllowedCidr=203.0.113.7/32
```

Cost notes: AWS accounts created after July 15, 2025 get the new Free Plan (up to $200 in credits for 6 months) instead of 12 months of free usage. A t3.micro (or t2.micro), a 10 GB gp3 volume and a public IPv4 address fit within it. Set an AWS Budget alert to be safe, and delete the stack (`aws cloudformation delete-stack --stack-name ledger-checkup`) when you're done.

### Updating a running site

Live site: **https://13-59-114-219.sslip.io** (AWS us-east-2, fixed IP 13.59.114.219).


Merge the change on GitHub, then run `./deploy/aws/repair.sh <region>` from CloudShell. Step-by-step instructions
with no coding: [docs/REDEPLOY.md](docs/REDEPLOY.md). To turn on HTTPS with a free certificate and a
fixed IP: `./deploy/aws/set-domain.sh <region> free` (or `<your-domain>`), step by step in [docs/HTTPS.md](docs/HTTPS.md).

### If the site doesn't load

The first boot takes about 5 minutes. If the address still refuses to connect after that, run this from CloudShell. It shows the server's setup log, pulls the latest code and restarts the app (no SSH needed):

```bash
cd ledger-checkup && git pull
./deploy/aws/repair.sh us-east-2          # use your stack's region
./deploy/aws/repair.sh logs us-east-2     # only show logs, change nothing
```

## Security

- **Business accounts.** Each business signs up with an email and password and only ever sees its own scans,
  receipts and reports (every query is filtered by account). Passwords are hashed with scrypt; sessions are
  random tokens in an HttpOnly, SameSite=Lax cookie, stored only as SHA-256 hashes. Wrong-password and sign-up
  attempts are rate limited, and changes from other sites are refused.
- `APP_PASSWORD` (HTTP Basic auth) guards the whole site until the first account exists. Set `ALLOW_SIGNUP=off` to close sign-ups.
- **Admin role.** The account whose email matches `ADMIN_EMAIL` (or the first account, if unset) is the site admin:
  it takes over any scans saved before accounts existed and gets an admin page listing every account, with
  password reset and delete. Everyone else is a regular user. Admins and regular users have separate password
  rules (`ADMIN_PASSWORD_MIN_LENGTH` / `ADMIN_PASSWORD_NEEDS` vs `USER_PASSWORD_MIN_LENGTH` / `USER_PASSWORD_NEEDS`;
  defaults 12 with upper+lower+number+symbol vs 10 with letter+number), plus an optional `USER_EMAIL_DOMAINS`
  allow-list for regular sign-ups. Common passwords and passwords containing the email name are refused.
- Reset a forgotten password on the server: `docker compose exec app python -m app.reset_password email 'new password'`.
- Uploaded books and the database stay on the server (`data/` is git-ignored).
- Restrict `AllowedCidr` to your own IP for extra protection.

## Roadmap

- QuickBooks Online / Xero import via OAuth
- PDF receipts and forwarding receipts by email
- Multi-user accounts and per-business workspaces
- Scheduled monthly scans with email summaries
- Sales-tax and payroll-tax sanity checks

## Disclaimer

Ledger Checkup helps spot likely bookkeeping problems. It is not a substitute for a CPA, and its AI answers can be wrong.

## License

MIT
