# Deploy SmartFlow to Render: step by step (one service)

Paper/practice mode only. `LIVE_TRADING` stays `false`; nothing sends broker orders.

`render.yaml` creates **one** Render web service, `smartflow`, that runs everything:

- the website `/app/`, the admin panel `/admin/` and the API
- the outcome monitor: verdicts, paper wallet, WAIT → READY TO ENTER alerts
- the scheduler: retraining, alert scan, drift checks
- the Telegram bot

`SINGLE_SERVICE=true` makes gunicorn run exactly one worker process and start the
background services inside it, so the bot and the monitors run once. Rate limits are kept
in memory (exact with one process), so no Redis is needed. Keep `numInstances: 1`: a
second instance would start a second bot. To scale out later, use
`deploy/render.multi-service.yaml`.

Cost: one paid web service. `render.yaml` uses the `standard` plan because the analysis
engine and nightly retraining need memory; check the price on the Blueprint screen.
`starter` is cheaper but may restart with "out of memory".

---

## Step 1. Create a new Telegram bot (and retire the old token)

1. In Telegram, open **@BotFather** (blue check mark) and send `/newbot`.
2. Send a display name, e.g. `SmartFlow Signals`.
3. Send a username ending in `bot`, e.g. `smartflow_signals_bot` (must be unique).
4. BotFather replies with the **token** (`123456789:AA...`). Treat it like a password: it
   goes only into Render (step 6) or `.env`, never into chat, screenshots or git.
5. Optional polish with BotFather: `/setdescription`, `/setabouttext`, `/setuserpic`, and
   `/setcommands` with:

   ```
   start - Start and register
   predict - Analyze a pair, e.g. /predict EURUSD
   best - Best pairs to trade now
   wallet - Paper wallet balance and results
   settings - Your analysis settings
   link - Link your website account
   feedback - Report a trade result
   ```

6. Old bot: `/mybots` → old bot → *API Token* → **Revoke current token**, so any old copy
   (an earlier deployment, a laptop) stops working.

Locally, `.env` has `LOCAL_TELEGRAM_BOT=off`, so `npm start` never polls the bot that
Render runs. To test the bot locally, make a second bot and put its token in
`LOCAL_TELEGRAM_BOT_TOKEN` (and set `LOCAL_TELEGRAM_BOT=on`).

## Step 2. Rotate the other exposed secrets

- **Alpha Vantage key**: request a new one.
- **OANDA practice token**: regenerate it (OANDA practice account → Manage API Access).
- **Old public repo**: delete the leaked `.env` and its history, or delete the repo.
- **Local MySQL password**: it appeared in `logs/smartflow.log`. Change it, update `.env`,
  and delete the old log lines.

## Step 3. Create the free database (TiDB Cloud Starter)

1. Sign up at <https://tidbcloud.com> and create a **Starter** (free) cluster. Pick the AWS
   region closest to your Render region (Render default: Oregon → `us-west-2`).
2. **Connect** → *Public* endpoint → *General / PyMySQL* → **Generate password**.
   Note host, port (`4000`), user (looks like `abc123.root`) and the password.
3. In the TiDB **SQL Editor** run: `CREATE DATABASE fx_ai;`
4. Build the `DATABASE_URL`. URL-encode the password (`@` → `%40`, `#` → `%23`,
   `/` → `%2F`, `%` → `%25`):

   ```
   mysql+pymysql://USER:ENCODED_PASSWORD@HOST:4000/fx_ai?ssl-mode=VERIFY_IDENTITY
   ```

   `ssl-mode=VERIFY_IDENTITY`: the connection is encrypted and TiDB's certificate is checked.
5. Test it from your PC before deploying (creates the tables and the admin user in TiDB;
   your local MySQL and `.env` are not changed):

   ```powershell
   $env:DATABASE_URL = Read-Host "Paste the TiDB DATABASE_URL"; .\.venv\Scripts\python.exe run.py migrate; Remove-Item Env:DATABASE_URL
   ```

   A fresh database starts empty. Your local users and history stay on your PC.

**What to give Claude:** nothing secret. Say "TiDB is ready" and, if you like, the
non-secret parts (host, port, user, database name). For a connection test, put the
`DATABASE_URL` in an environment variable or a separate `.env.tidb` file yourself and say
where it is; Claude runs the test without printing it. Never paste the password or the full
URL into the chat.

## Step 4. Set up email (needed for password resets)

The app refuses to start in production without SMTP. A free option:

- **Gmail**: turn on 2-step verification, create an *App password*, then
  `SMTP_HOST=smtp.gmail.com`, `SMTP_PORT=587`, `SMTP_USER=you@gmail.com`,
  `SMTP_PASSWORD=<app password>`, `SMTP_FROM=you@gmail.com`.
- Or a provider with a free plan (Brevo, Mailjet, Resend): use their SMTP details.

## Step 5. Push the code

```powershell
git push origin main
```

Render deploys automatically only after the GitHub **CI** checks pass
(`autoDeployTrigger: checksPass`): check the Actions tab on GitHub is green.

## Step 6. Create the Blueprint on Render

1. <https://dashboard.render.com> → **New** → **Blueprint** → connect GitHub → pick this repo.
2. Render shows one service, `smartflow`, and asks for its secrets:

| Variable | Value |
|---|---|
| `DATABASE_URL` | the TiDB URL from step 3 |
| `SECRET_KEY` | a long random value (command below) |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | your admin login (strong password) |
| `CORS_ORIGINS` | `https://smartflow.onrender.com` (your service URL; add a custom domain later, comma-separated) |
| `OANDA_API_KEY` | the new OANDA practice token (making another token later revokes this one: update it here too) |
| `ALPHA_VANTAGE_API_KEY` | the new key (optional backup data source) |
| `TELEGRAM_BOT_TOKEN` | the new bot token from step 1 |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | from step 4 |
| `ARTIFACT_S3_*`, `AWS_*`, `SENTRY_DSN`, `SYSTEM_RESTART_WEBHOOK` | leave empty (optional) |

   Make a `SECRET_KEY`:

   ```powershell
   .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"
   ```

3. If Render named the service differently, its URL is on the service page: use that URL
   in `CORS_ORIGINS`.
4. Check the plan and price, then **Apply**.

## Step 7. Watch the first deploy

In the service's **Logs**:

- `python run.py migrate` runs first (pre-deploy): it creates the tables, stamps Alembic at
  `012_wallet_positions` and creates the admin.
- Then gunicorn starts and logs
  `Single-service mode: API + monitors + scheduler + Telegram bot running in one process.`
  and `Telegram bot polling started.`
- `Unsafe production configuration:` lists exactly which variable is missing or weak: fix it
  under **Environment** and redeploy.
- A Telegram `Conflict` error means another copy uses the same token: revoke it (step 1).

## Step 8. Smoke-test the live site

```powershell
.\.venv\Scripts\python.exe scripts\smoke_test.py https://smartflow.onrender.com
```

With sign-in, live prices and the wallet:

```powershell
$env:SMOKE_EMAIL = Read-Host "Admin email"; $env:SMOKE_PASSWORD = Read-Host "Password"; .\.venv\Scripts\python.exe scripts\smoke_test.py https://smartflow.onrender.com --login; Remove-Item Env:SMOKE_EMAIL, Env:SMOKE_PASSWORD
```

Then by hand:

1. Open `https://smartflow.onrender.com/app/`, register a user, approve it in `/admin/`,
   set a balance in Settings.
2. Run an analysis (try XAUUSD): the live chart ticks and the candle timer counts down.
3. Message the new bot `/start`, link the account (`/link CODE` from the website's Telegram
   page), and check a web analysis is copied to the chat.
4. Accept a signal: the timing warning and the ideal entry appear; the wallet shows the trade.
5. Admin → **Operations**: `api`, `ai-worker`, `scheduler` and `telegram` all show healthy
   (in one-service mode they are the same process).

## Step 9. After launch

- Run 2–4 weeks of paper trading with beta users and watch **Performance** before
  charging anyone.
- Health: `/readyz`, admin **Operations**, Render metrics. Add `SENTRY_DSN` for error alerts.
- Deploys restart the service: the bot and monitors stop for the ~1 minute the restart takes.
- Backups: TiDB Starter keeps automatic backups; export important data regularly.
- Trained models are stored in the database and restored after a redeploy. Setting
  `ARTIFACT_S3_BUCKET` (S3/R2) stores them in that bucket instead.
