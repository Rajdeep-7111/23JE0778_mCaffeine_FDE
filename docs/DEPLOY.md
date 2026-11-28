# Deploying PO Tracker: Supabase (login, database, files) + Render (the app)

Supabase hosts the **login, the Postgres database and the PDF storage**. It does not run Python apps, so the
FastAPI app itself runs on **Render** (free, Docker). Both are free tiers and need no card.

You will collect these values along the way. Keep them in a private note; they never go into git:

| Variable | Where it comes from |
|---|---|
| `DATABASE_URL` | Supabase → **Connect** → Session pooler |
| `SUPABASE_URL` | Supabase → Project Settings → Data API (`https://<ref>.supabase.co`) |
| `SUPABASE_ANON_KEY` | Supabase → Project Settings → API Keys → publishable key (or legacy `anon`) |
| `SUPABASE_SERVICE_ROLE_KEY` | Supabase → Project Settings → API Keys → secret key (or legacy `service_role`) |
| `SUPABASE_JWT_SECRET` | only for legacy HS256 projects (step 1.5); usually left empty |
| `DEMO_USER_PASSWORD` | you choose it: the password for creator1, creator2, approver1, lead1 |

---

## 1. Supabase project

1. **Create the project.** Go to https://supabase.com, sign in, then **New project**.
   - Name: `potrack`.
   - Region: **South Asia (Mumbai)**.
   - **Database password:** generate one and save it. Letters and digits only is easiest: characters like `@ : / # ?` must be URL-encoded inside `DATABASE_URL`.
   - Wait about 2 minutes for it to start.

2. **Database connection string (`DATABASE_URL`).**
   - Click **Connect** at the top of the project, then **Connection String** → **Session pooler**.
   - Copy the URI. It looks like:
     `postgresql://postgres.abcdefghijkl:[YOUR-PASSWORD]@aws-0-ap-south-1.pooler.supabase.com:5432/postgres`
   - Replace `[YOUR-PASSWORD]` (including the brackets) with the database password.
   - Use the **Session pooler**, not "Direct connection". The direct address is IPv6-only, and Render's free plan can only reach IPv4.

3. **Project URL (`SUPABASE_URL`).** Project Settings → **Data API** → Project URL, e.g. `https://abcdefghijkl.supabase.co`.

4. **API keys.** Project Settings → **API Keys**. Either kind works:
   - **New keys:** *Publishable key* (`sb_publishable_…`) → `SUPABASE_ANON_KEY`; *Secret key* (`sb_secret_…`, click Reveal) → `SUPABASE_SERVICE_ROLE_KEY`.
   - **Legacy tab:** `anon` → `SUPABASE_ANON_KEY`; `service_role` → `SUPABASE_SERVICE_ROLE_KEY`.

   The secret / service_role key is all-powerful. It only ever goes into `.env` and Render, never into the browser or git.

5. **Token signing (`SUPABASE_JWT_SECRET`).** Project Settings → **JWT Keys**.
   - If the *current* key is an **ECC (P-256) or RSA** key (the default on new projects), leave `SUPABASE_JWT_SECRET` empty. The app fetches the public keys itself.
   - If the current key is **Legacy HS256 (shared secret)**, copy the legacy JWT secret into `SUPABASE_JWT_SECRET`.

   This only matters for API calls that use a bearer token. Browser login works either way.

6. **Storage bucket.** **Storage** → **New bucket**.
   - Name: `purchase-orders`.
   - **Public bucket: OFF** (private).
   - Optional: file size limit `5 MB`, allowed MIME type `application/pdf`.
   - Save. No storage policies are needed: the app uses the secret key on the server and hands browsers only 5-minute signed links.

7. **Auth settings.**
   - **Authentication** → **Sign In / Providers**: make sure **Email** is enabled.
   - Turn **off** "Allow new users to sign up". Only the app creates users. Anyone who signs up anyway gets no access, because they have no row in our `users` table.

You do **not** create tables or users by hand. On first start the app creates its tables (plus the append-only trigger) and the 4 test users, already confirmed, in Supabase Auth.

---

## 2. Test the Supabase setup from your laptop

Edit `.env` (it stays on your machine; `.gitignore` excludes it):

```
APP_ENV=development
SECRET_KEY=<keep the existing value>
DATABASE_URL=postgresql://postgres.<ref>:<db-password>@aws-0-ap-south-1.pooler.supabase.com:5432/postgres
AUTH_MODE=supabase
STORAGE_MODE=supabase
STORAGE_BUCKET=purchase-orders
SUPABASE_URL=https://<ref>.supabase.co
SUPABASE_ANON_KEY=<publishable / anon key>
SUPABASE_SERVICE_ROLE_KEY=<secret / service_role key>
SUPABASE_JWT_SECRET=
OCR_ENABLED=true
DEMO_USER_PASSWORD=<choose one, at least 8 characters>
```

Then run:

```
.venv\Scripts\python scripts\check_deploy.py
```

Expect:
```
PASS  database - tables ready; new users: creator1, creator2, approver1, lead1
PASS  supabase auth - 4 users signed in and their tokens verified
PASS  file storage - supabase storage: upload, signed link and delete all work; bucket is private
```

In Supabase you should now see the 4 users under **Authentication → Users**, and the tables under **Table Editor**.

Optional: run the app against Supabase with `.venv\Scripts\python -m uvicorn potrack.main:app --port 8000`, open http://localhost:8000, sign in as `creator1` and upload `samples/sample_1_digital.pdf`.

---

## 3. Put the code on GitHub

Create a **new public** repo named `<AdmissionNumber>_mCaffeine_FDE`. Then, from the project folder:

```
git init
git add .
git status          # check that .env, .venv and .data are NOT listed
git commit -m "PO Tracker: FastAPI app with Supabase auth, Postgres and storage"
git branch -M main
git remote add origin https://github.com/<you>/<AdmissionNumber>_mCaffeine_FDE.git
git push -u origin main
```

The brief wants commits made as you go, so commit each later change separately.

---

## 4. Deploy the app on Render

1. https://render.com → sign in with GitHub → **New** → **Blueprint** → choose the repo. Render reads `render.yaml`.
2. It asks for the values marked `sync: false`. Paste:
   - `DATABASE_URL`
   - `SUPABASE_URL`
   - `SUPABASE_ANON_KEY`
   - `SUPABASE_SERVICE_ROLE_KEY`
   - `DEMO_USER_PASSWORD`: the same one as in step 2.

   `SECRET_KEY` is generated by Render. `APP_ENV=production`, `AUTH_MODE=supabase` and `STORAGE_MODE=supabase` are already set. If your project needs `SUPABASE_JWT_SECRET` (step 1.5), add it under the service's **Environment** tab.
3. Click **Apply**. The first Docker build takes about 5 minutes (it installs Tesseract).
4. When it shows **Live**, open `https://<service>.onrender.com/health`. Expect `{"status":"ok","database":"ok"}`.

If you'd rather not use a Blueprint: **New → Web Service** → the repo → Language **Docker**, Instance **Free**, Health Check Path `/health`, and add the same environment variables by hand, plus `APP_ENV=production`, `AUTH_MODE=supabase`, `STORAGE_MODE=supabase`, `STORAGE_BUCKET=purchase-orders`, `OCR_ENABLED=true` and a `SECRET_KEY` (64 random hex characters).

---

## 5. Check the live app

1. Sign in as `creator1` and upload `sample_1_digital.pdf`: every field should be filled in. Click **Open original PDF** (served from the private bucket via a signed link). Submit.
2. Upload `sample_3_resent.pdf`: it should be refused with "already exists".
3. Sign in as `lead1`: lead1 sees creator1's PO under **To decide** and can approve it. Upload a PO as lead1, submit it, and confirm lead1 can't approve their own.
4. Sign in as `approver1` and approve or reject with a reason. Check the History panel.
5. Put the live URL and the 4 logins (with `DEMO_USER_PASSWORD`) at the top of `README.md`, then commit and push. Render redeploys on every push.

---

## Troubleshooting

| What you see | Cause and fix |
|---|---|
| Render deploy fails, log shows `config problem: ...` | A variable is missing or wrong; the log names it. Fix it under **Environment**; Render redeploys. |
| `/health` → 503 `database: unreachable` | Wrong `DATABASE_URL`, or the Supabase project is paused (free projects pause after ~1 week idle: Dashboard → **Restore project**). |
| `password authentication failed` | Wrong DB password, or the user in the URL isn't `postgres.<ref>` (the pooler needs the project ref in the username). |
| `Network is unreachable` / timeout to `db.<ref>.supabase.co` | You used the direct connection. Use the **Session pooler** URI. |
| Login page: "Sign-in is temporarily unavailable" | `SUPABASE_URL` or `SUPABASE_ANON_KEY` is wrong. Render logs show the status code Supabase returned. |
| Login: "Wrong username/email or password" for the test users | `DEMO_USER_PASSWORD` differs from the one used when the users were first created. Existing passwords are never overwritten: reset the password in Supabase → Authentication → Users, or delete the 4 users there and restart the app. |
| Upload: "PDF could not be saved" / `Bucket not found` | The bucket name isn't exactly `purchase-orders`, or `SUPABASE_SERVICE_ROLE_KEY` is the anon key by mistake. |
| API bearer token always 401 | Legacy HS256 project: set `SUPABASE_JWT_SECRET` (step 1.5). |
| First request takes ~1 minute | Render's free tier sleeps after 15 minutes idle. Normal. |
