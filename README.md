# PO Tracker: purchase order intake and approval (PEP Brands FDE assignment)

**Admission number:** `<ADMISSION_NUMBER>` · **Name:** `<FULL NAME>`

**Live URL:** `<https://your-app.onrender.com>` · health check: `<https://your-app.onrender.com>/health`
(Render's free tier sleeps when idle: the first request after a pause can take up to a minute.)

| Login (username or email) | Role | Why it exists |
|---|---|---|
| `creator1` / `creator1@potrack.example.com` | Creator | Raises POs |
| `creator2` / `creator2@potrack.example.com` | Creator | Shows creators can't see each other's POs |
| `approver1` / `approver1@potrack.example.com` | Approver | Decides POs |
| `lead1` / `lead1@potrack.example.com` | Creator + Approver | Shows nobody can approve their own PO |

All four use the password `<DEMO_USER_PASSWORD>` (test accounts only).

## What works

- **Core A:** sign-in through **Supabase Auth**, which stores and checks the passwords. Roles live in our own `users` table. DRAFT → SUBMITTED → APPROVED / REJECTED → resubmit, all enforced on the server. Append-only history: who, what, database time, remark.
- **Core B:** Docker on Render, Postgres on Supabase, PDFs in a **private** Supabase Storage bucket opened through 5-minute signed links. `/health` checks the database. Friendly error pages carry a reference id, every request is logged with a timestamp, and secrets come only from env vars.
- **Part 1 L1 + L2:** the header, the total and every line item are read from digital PDFs into an editable form and table. All 5 checks run on the server, highlight the failing fields and block submit.
- **Optional OCR challenge: done.** Sample 4's garbled text layer is detected; the page is read with Tesseract, including its different template, and goes through the same checks.
- **76 automated tests** (reading, checks, every rule in section 3, HTML forms, Supabase login against a fake server). They pass on SQLite and on PostgreSQL 16.

Results on the samples (full JSON in [`outputs/`](outputs/), made by `python scripts/read_samples.py`):

| File | Read by | PO / date / vendor | Lines | Printed vs lines | Outcome |
|---|---|---|---|---|---|
| sample_1_digital | text layer | PO-2026-001 / 15-11-2026 / ABC Industries | 5 (wrapped description joined) | ₹2,54,200 = ₹2,54,200 | all checks pass |
| sample_2_mismatch | text layer | PO-2026-003 / 20-11-2026 / XYZ Cosmetics LLP | 3 | ₹1,42,500 ≠ ₹1,24,500 | **PO maths fails**, total highlighted, submit blocked |
| sample_3_resent | text layer | PO-2026-001 / "15 Nov 2026" | 5 | equal | **upload refused, 409 "PO number PO-2026-001 already exists"** |
| sample_4_garbled | OCR | PO-2026-005 / 22-11-2026 / Green Leaf Naturals | 4 | ₹1,91,400 = ₹1,91,400 | passes, with "read by OCR, check every value" |
| sample_4, OCR off | none | – | – | – | "can't be read automatically: its text layer is garbled (11% normal characters)"; empty form |

## Run locally

```bash
py -3.12 -m venv .venv && .venv\Scripts\activate        # macOS/Linux: python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
copy .env.example .env      # set SECRET_KEY and DEMO_USER_PASSWORD; keep AUTH_MODE=local, STORAGE_MODE=local, DATABASE_URL=sqlite:///./.data/potrack.db
uvicorn potrack.main:app --reload --port 8000             # http://localhost:8000; tables and the 4 users are created on start
pytest -q                                                 # 76 tests
```
Local mode needs no internet: bcrypt hashes in our own table, files in `./.data`. For OCR, install Tesseract (`apt install tesseract-ocr`, `brew install tesseract` or `scoop install tesseract`). Without it, scans fall back to manual entry. `TEST_DATABASE_URL=postgresql://…` runs the tests on Postgres.

## Deploy (free tiers, no card)

Step-by-step guide with troubleshooting: **[docs/DEPLOY.md](docs/DEPLOY.md)**. In short:

1. **Supabase:** create a project.
   - Connect → *Session pooler*: copy the URI into `DATABASE_URL`.
   - Project Settings → Data API / API Keys: copy the project URL, the publishable (or legacy `anon`) key and the secret (or legacy `service_role`) key.
   - Storage: create a **private** bucket called `purchase-orders`.
   - Authentication → Sign In / Providers: turn **off** "Allow new users to sign up". A stranger who signs up anyway still gets nothing, because they have no row in our `users` table.
2. **Check from your machine:** put the values in `.env` with `AUTH_MODE=supabase` and `STORAGE_MODE=supabase`, then run `python scripts/check_deploy.py`. It creates the tables and the 4 users, signs each one in, and round-trips a PDF through the bucket (failing if the bucket is public). Expect three `PASS` lines.
3. **Render:** New → Blueprint → this repo (`render.yaml` + `Dockerfile`). Fill in `DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_ROLE_KEY` and `DEMO_USER_PASSWORD`. Render generates `SECRET_KEY`.
4. Open `/health` and expect `{"status":"ok","database":"ok"}`. Supabase pauses free projects after about a week idle; resume it from the dashboard.

## Architecture and the request journey

```mermaid
flowchart LR
  B[Browser: HTML pages] --> A
  C[curl / Postman: JSON API + Bearer token] --> A
  A[FastAPI app on Render<br/>Docker, uvicorn] -->|password sign-in, token keys| SA[(Supabase Auth)]
  A -->|SQL via psycopg| DB[(Supabase Postgres<br/>users, purchase_orders,<br/>line_items, history_events)]
  A -->|service key, server side only| ST[(Supabase Storage<br/>private bucket)]
  A -->|log lines with timestamps| L[Render logs]
  B -. 5-minute signed link .-> ST
```

Browsers and API clients only ever talk to the app. Every rule is checked there, in one place.

**What happens when a creator clicks "Upload and read":**
1. **Browser → app:** `POST /pos/new` (multipart) with the session cookie and a CSRF token. API clients use `POST /api/pos` with `Authorization: Bearer …`.
2. **Who is it?** `auth.current_user` reads the signed session cookie (or verifies the bearer token's signature, expiry, audience and issuer) and reloads the user from the DB. No user → 401 (or a redirect to login). No Creator role → 403.
3. **Is it a PDF?** At most 5 MB (otherwise 413) and it must start with `%PDF-` (otherwise 415).
4. **Read it, in memory:** pdfplumber gets the words and their positions → quality test → parser. If the text is unusable, the page is OCR'd (see below). The route is a plain `def`, so FastAPI runs this in a worker thread and the server keeps answering `/health` while OCR runs.
5. **Duplicate?** If the normalised PO number exists, stop with 409. Nothing is stored, and the message doesn't say whose PO it is.
6. **App → storage:** upload to the private bucket as `po/<yyyy>/<mm>/<uuid>.pdf`.
7. **App → database:** one transaction inserts the PO (DRAFT), its lines and a `CREATED` history row. The `UNIQUE` constraint on `po_number_key` is the final guard: if two uploads race, the loser gets 409 and its stored file is deleted.
8. **Response:** a 303 redirect to `/pos/<id>`. That page runs the 5 checks on the stored values, highlights failed fields, and says how the PDF was read.

## Readable vs unreadable PDFs ([`reading/quality.py`](potrack/reading/quality.py))

The amount of text is not enough: sample 4 has 328 characters and all of them are garbage. The text is used only if **both** tests pass:
1. **Characters:** at least 85% of non-space characters are ordinary ones (letters, digits, ₹, everyday punctuation). Samples 1–3 score 100%; sample 4 scores 11%.
2. **Structure:** the parser finds at least two PO landmarks: the PO-number label, the date label, the vendor label, the total label, or a line-item table header. This catches text built from normal letters that is still scrambled, or a PDF that isn't a PO.

If either test fails, the user is told why in plain words and gets an empty form. It is never pre-filled with garbage.

**How the parser works ([`reading/po_parser.py`](potrack/reading/po_parser.py)):** both sources (text layer and OCR) produce words with boxes. [`words.py`](potrack/reading/words.py) groups them into rows and splits each row into chunks at wide gaps.
- **Header fields:** find a label chunk ("PO Number", "P.O. #", "Purchase Order No.", "Order Date", "Vendor", "Supplier", "Grand Total"). The value is in the same chunk, in the next chunk on the row, or in the chunk directly **below** (sample 4 prints labels above their values).
- **Line items:** find the table header row ("SKU / Item Code", "Description", "Qty", "Unit Price / Rate", "Amount"). Each chunk below it goes into the column it overlaps most, which works for left-aligned text and right-aligned numbers alike. A row with only description text continues the line above it (sample 1's wrapped description).

**OCR, the optional challenge ([`reading/sources.py`](potrack/reading/sources.py)):** runs only when the text layer fails. Pages are rendered at 300 dpi with pypdfium2 and read by Tesseract. I compared the page-segmentation modes on sample 4:
- **psm 3, 4 and 6** (paragraph modes) skipped the shaded table header row.
- **psm 11** (sparse text) found the header but skipped the boxed, bold "Grand Total" line.

So the app runs psm 11 first, and only if the total or the table is missing does it run psm 3 and add the words that don't overlap what it already has. The result must pass the same quality test, the same parser and the same 5 checks. OCR'd POs always show "check every value against the PDF", and fields whose OCR confidence is below 80 are named (on sample 4, the total: "Rs." was read at 47% confidence).

**Where OCR fails:**
- Look-alike characters: it read the supplier GSTIN as `O2AAGFG…` instead of `02AAGFG…`.
- Whole rows or lines dropped, depending on the layout mode (see above).
- Skewed, faint or phone-photo scans, stamps over text, and handwriting.

The maths checks are the safety net: a misread digit in a quantity, price or amount almost always breaks qty × price = line total, or the sum of lines = total. A misread PO number or vendor name is not caught by maths, which is why OCR'd POs carry the warning.

## Access control: 401 / 403 / 404 / 409, and where each check lives

All rules are in **[`potrack/policy.py`](potrack/policy.py)**. The HTML pages ([`pages.py`](potrack/pages.py)) and the JSON API ([`api.py`](potrack/api.py)) both call [`workflow.py`](potrack/workflow.py), which calls the policy before every action. Hidden buttons are only cosmetic.

| Code | Meaning | Where |
|---|---|---|
| 401 | not signed in, or a bad or expired token | `auth.current_user` ([auth.py:250](potrack/auth.py)), on every protected route |
| 403 | not your PO / your role can't do this | `policy.require_view`, `require_edit`, `require_submit`, `require_creator_role`, `require_approver_role`, `require_decide` |
| 404 | no PO with that id | `workflow.load_po` ([workflow.py:35](potrack/workflow.py)) |
| 409 | allowed, but not in this status / already decided / duplicate number / stale edit | `policy` (status rules) and the conditional UPDATEs in `workflow` |
| 422 | invalid input, missing reject reason, or checks failing on submit | `workflow.clean_input`, `reject_po`, `submit_po` |

- **I return 403, not 404, for someone else's PO.** PO ids are random UUIDs, so they can't be guessed or counted. A 403 therefore reveals nothing that a 404 would hide, and "you don't have access" is clearer when a colleague forwards a link. Approvers see every PO that has been submitted, but never other people's drafts.
- **Approve/reject:** the role is checked first, before the PO is even loaded. Then "you raised this" is refused **whatever roles you hold** (lead1), then the status must be SUBMITTED.
- **Race safety:** submit, approve and reject are conditional updates (`UPDATE … WHERE id=? AND status='SUBMITTED' AND created_by_id<>?`). If two clicks arrive together, exactly one wins and the others get 409 (there is a test with 4 threads). Edits carry a `revision` number (optimistic locking), so a stale tab can't overwrite newer data.
- **History is append-only:** there is no API to change it, and a database trigger refuses `UPDATE` and `DELETE` on `history_events`, even for raw SQL.

## Key decisions and libraries

- **One FastAPI app with server-rendered Jinja pages plus a small JSON API.** No SPA and no build step. FastAPI, SQLAlchemy 2, psycopg 3, Supabase Auth (PyJWT verifies its tokens through JWKS), Starlette signed-cookie sessions (`HttpOnly`, `SameSite=Lax`, `Secure` in production), CSRF tokens on every form, pdfplumber, pypdfium2, pytesseract. **No starter template.**
- **Rules, not an LLM, for reading PDFs.** Every value can be traced to a place on the page, supplier documents never leave our servers, and nothing can invent a plausible total. What the reader produced is saved with each PO (`extraction_raw`) for audit.
- **Money is integer paise; quantities are `Decimal`.** No floats anywhere, and the API returns amounts as decimal strings. Dates are stored as ISO and shown as DD-MM-YYYY. Times come from the DB server and are shown in IST.
- **PO numbers are normalised** before the UNIQUE check (upper-case, no spaces, any dash → `-`), so `po 2026–001` and `PO-2026-001` collide.
- **Checks run again on submit from the database**, not from what the browser sent. A PO with no line items shows "Line items not checked" as a warning, never a silent pass.
- **Login throttling:** 5 failures per (IP, login) per 15 minutes → 429, on top of Supabase's own limits.
- **The app refuses to start with a bad production config** (short `SECRET_KEY`, SQLite, local file storage), and logs exactly which variable is wrong.

## Monday morning: "the Approve button is failing and 12 POs are due by noon"

1. Open `/health`. A 503 with `database: unreachable` means it's the database: has the Supabase project been paused, or has the password or `DATABASE_URL` changed? Resume the project or fix the variable in Render.
2. Ask for the **reference** on the error page, and search Render's logs for `req=<reference>`. The line shows the route, the status, the user and the stack trace.
3. Look at the status the user saw: a 409 means another approver got there first; a 403 means it's their own PO or they lack the Approver role. Neither is a bug, but the fix is to have another approver decide, or to give the role in the `users` table.
4. Check the startup log for `config problem:` lines and `started env=… auth=… storage=…`. A failed deploy leaves the old version running.

## Known limitations / next steps

- Only the first 4 pages are read. Tables that continue onto the next page work only if the header row repeats.
- A brand-new supplier template may need a label or column name added in `po_parser.py`.
- On Render's free CPU, OCR takes 10–30 s per page. At volume it should move to a background job queue, with the page polling for the result.
- Not built yet:
  - password reset screens (Supabase Auth supports it, but it isn't in the UI);
  - email notifications to approvers;
  - approval limits by amount;
  - pagination (lists stop at 500);
  - CSV export for audit;
  - pulling POs straight from the shared mailbox.
- Logging out ends the browser session at once. An API bearer token stays valid until it expires (1 hour).

## AI usage

Built with Claude Code. The unedited session export is in [`ai-session/`](ai-session/).
