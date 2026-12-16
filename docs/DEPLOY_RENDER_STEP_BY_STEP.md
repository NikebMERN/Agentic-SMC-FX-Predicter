# Deploy SmartFlow to Render: step by step

Paper/practice mode only. `LIVE_TRADING` stays `false`; nothing sends broker orders.

What gets created from `render.yaml` (one Blueprint):

| Service | What it does | Runs the Telegram bot? |
|---|---|---|
| `smartflow-api` (web, 2 instances) | Website `/app/`, admin `/admin/`, API, analyses, live chart | No (sends messages only) |
| `smartflow-worker` | Outcome monitor: verdicts, paper wallet, WAIT→ready alerts, delivery queue | No |
| `smartflow-telegram` | The Telegram bot (the only copy that polls Telegram) | **Yes** |
| `smartflow-scheduler` | Scheduled retraining and maintenance jobs | No |
| `smartflow-cache` | Redis (Render Key Value) for rate limits and caching | No |

Costs: Render has no free background workers, and `render.yaml` uses the `standard` plan
for everything. Check the monthly total on the Blueprint screen before you confirm, and
see "Cheaper beta sizing" at the end.

---

## Step 1. Rotate every secret that was ever exposed

Do this first; the new values go into Render in step 6.

1. **Telegram bot token.** In Telegram, open @BotFather → `/mybots` → your bot →
   *API Token* → *Revoke current token*. Copy the new token.
2. **Alpha Vantage key.** Request a new key and stop using the old one.
3. **OANDA practice token.** Regenerate it in the OANDA practice account (Manage API Access).
4. **Old public repo.** Delete the leaked `.env` from it (and its git history), or delete
   the repo.
5. **Local MySQL password.** It appeared in `logs/smartflow.log`. Change it, update `.env`,
   and delete the old log lines.

Keep the new values out of git; only `.env` (local) and Render hold them.

## Step 2. Create the free MySQL-compatible database (TiDB Cloud Starter)

1. Sign up at <https://tidbcloud.com> and create a **Starter** (free) cluster in the region
   closest to your Render region (Render default: Oregon, US West).
2. Click **Connect** → choose **General / Python (PyMySQL)**, generate a password, and note
   host, port (4000), user (looks like `xxxx.root`) and password.
3. Create the database: in the SQL editor run `CREATE DATABASE fx_ai;`
4. Build the `DATABASE_URL` (URL-encode the password: `@` → `%40`, `#` → `%23`, `/` → `%2F`):

   ```
   mysql+pymysql://USER:ENCODED_PASSWORD@HOST:4000/fx_ai?ssl-mode=VERIFY_IDENTITY
   ```

   `ssl-mode=VERIFY_IDENTITY` makes the app encrypt the connection **and** check TiDB's
   certificate.
5. Optional local test before deploying (PowerShell, from the repo; nothing is written to
   your real `.env`):

   ```powershell
   $env:DATABASE_URL = "mysql+pymysql://USER:ENCODED_PASSWORD@HOST:4000/fx_ai?ssl-mode=VERIFY_IDENTITY"; .\.venv\Scripts\python.exe run.py migrate; Remove-Item Env:DATABASE_URL
   ```

   It creates all tables and the admin user. A fresh database starts empty: your local
   users and history stay on your PC.

## Step 3. Set up email (needed for password resets)

The API refuses to start in production without SMTP. A free option:

- **Gmail**: turn on 2-step verification, create an *App password*, then use
  `SMTP_HOST=smtp.gmail.com`, `SMTP_PORT=587`, `SMTP_USER=you@gmail.com`,
  `SMTP_PASSWORD=<app password>`, `SMTP_FROM=you@gmail.com`.
- Or a transactional provider with a free plan (Brevo, Mailjet, Resend): use their SMTP
  details.

## Step 4. Make sure only Render will run the Telegram bot

Telegram delivers messages to one running copy of a bot. Before Render starts:

1. Local: `.env` contains `LOCAL_TELEGRAM_BOT=off`, so `npm start` runs the website
   without the bot. (For local bot testing, create a second bot and put its token in
   `LOCAL_TELEGRAM_BOT_TOKEN`.)
2. Any older deployment (another Render service, a VPS, a laptop) that uses this bot:
   stop it. Revoking the token in step 1 also cuts off every old copy.

## Step 5. Push the code

```powershell
git push origin main
```

`render.yaml` deploys automatically only after the GitHub **CI** checks pass
(`autoDeployTrigger: checksPass`). Check the Actions tab on GitHub is green.

## Step 6. Create the Blueprint on Render

1. <https://dashboard.render.com> → **New** → **Blueprint** → connect GitHub → pick this repo.
2. Render reads `render.yaml` and asks for every secret (`sync: false`). Fill them in:

| Variable | smartflow-api | smartflow-worker | smartflow-telegram | smartflow-scheduler |
|---|:-:|:-:|:-:|:-:|
| `DATABASE_URL` (step 2) | ✔ | ✔ | ✔ | ✔ |
| `SECRET_KEY` (same long random value everywhere) | ✔ | ✔ | ✔ | ✔ |
| `OANDA_API_KEY` (practice token) | ✔ | ✔ | | ✔ |
| `ALPHA_VANTAGE_API_KEY` (optional backup) | ✔ | ✔ | | ✔ |
| `TELEGRAM_BOT_TOKEN` (new token) | ✔ | ✔ | ✔ | |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` (strong) | ✔ | | | |
| `CORS_ORIGINS` = `https://smartflow-api.onrender.com` | ✔ | | | |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | ✔ | | | |
| `ARTIFACT_S3_*`, `AWS_*`, `SENTRY_DSN`, `SYSTEM_RESTART_WEBHOOK` | leave empty (optional) | | | |

   Make a `SECRET_KEY`:

   ```powershell
   .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"
   ```

   If you later add a custom domain, put it in `CORS_ORIGINS` too (comma-separated).
3. Check the plans and the monthly total, then **Apply**.

## Step 7. Watch the first deploy

- Each service's **Logs** tab. `smartflow-api` first runs `python run.py migrate`
  (pre-deploy): it creates/upgrades tables, stamps Alembic at `012_wallet_positions`, and
  creates the admin.
- A service that stops with `Unsafe production configuration:` lists exactly which
  variable is missing or weak. Fix it under **Environment** and redeploy.
- `smartflow-telegram` should log `Telegram bot polling started.` once, and **no**
  `Conflict` errors. A conflict means another copy still uses the token (step 4).

## Step 8. Smoke-test the live site

```powershell
.\.venv\Scripts\python.exe scripts\smoke_test.py https://smartflow-api.onrender.com
```

All checks should pass. To include sign-in, live prices and the wallet:

```powershell
$env:SMOKE_EMAIL = "your-admin-email"; $env:SMOKE_PASSWORD = Read-Host "Password"; .\.venv\Scripts\python.exe scripts\smoke_test.py https://smartflow-api.onrender.com --login; Remove-Item Env:SMOKE_EMAIL, Env:SMOKE_PASSWORD
```

Then by hand:

1. Open `https://smartflow-api.onrender.com/app/`, register a user, approve it in
   `/admin/`, set a balance in Settings.
2. Run an analysis (try XAUUSD), check the live chart ticks and the candle timer counts down.
3. In Telegram send `/start` to the bot, link the account (`/link CODE` from the website's
   Telegram page) and check a web analysis is copied to the chat.
4. Accept a signal: the timing warning and ideal entry appear; the wallet shows the trade.

## Step 9. After launch

- Run 2–4 weeks of paper trading with beta users and watch **Performance** before charging
  anyone.
- Health: `/readyz`, the admin **Operations** page, Render metrics. Add `SENTRY_DSN` for
  error alerts.
- Backups: TiDB Starter keeps automatic backups; export important data regularly.
- Models: without `ARTIFACT_S3_BUCKET`, models retrained by the scheduler stay on that
  instance (logged as an advisory). Add S3/R2 storage before relying on retraining.

## Cheaper beta sizing

For a small beta you can lower costs in the Render dashboard (or in `render.yaml`):
`smartflow-api` to 1 instance, workers to the `starter` plan, Key Value to `starter`
(Render's free Key Value keeps data only in memory and loses it on restart: fine for rate
limits, not for anything you need to keep). Watch memory: the analysis engine
(pandas + scikit-learn) needs room, so if a service restarts with "out of memory",
move it back up a plan.
