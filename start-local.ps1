<#
.SYNOPSIS
  One command to run SmartFlow locally (what `npm start` calls).

.DESCRIPTION
  1. Creates .venv on Python 3.12 if it is missing.
  2. Installs requirements-dev.txt into it whenever that file (or requirements.txt) changes.
  3. In LOCAL mode (the default) overrides the production settings in .env for this
     process only: local database (MySQL from MYSQL_* in .env if it is running, else
     SQLite smc_local.db; a remote DATABASE_URL is never used), development mode, no Redis,
     no alert emails, Telegram bot off.
     The Telegram bot runs too: with LOCAL_TELEGRAM_BOT_TOKEN (a test bot) if set, else with
     TELEGRAM_BOT_TOKEN. LOCAL_TELEGRAM_BOT=off in .env starts the website without the bot.
     to .env; it is used instead of the production token.
  4. Runs `run.py <command>` with any extra arguments.

.EXAMPLE
  .\start-local.ps1                  # everything: API + user app + admin (+ test bot if configured)
  .\start-local.ps1 dev              # same with live-reloading frontends
  .\start-local.ps1 predict EURUSD
  .\start-local.ps1 test             # pytest
  .\start-local.ps1 start -Production   # uses .env exactly as-is (asks for confirmation)
#>
param(
    [Parameter(Position = 0)]
    [string]$Command = "start",
    [switch]$Production,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Rest = @()
)

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"

# --- 1. virtual environment -------------------------------------------------
if (-not (Test-Path $venvPython)) {
    Write-Host "Creating .venv with Python 3.12..." -ForegroundColor Cyan
    & py -3.12 -m venv .venv
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Python 3.12 not found. Install it from python.org, then rerun." -ForegroundColor Red
        exit 1
    }
}

# --- 2. dependencies (only when requirements change) -----------------------
$stamp = Join-Path $PSScriptRoot ".venv\.requirements.sha256"
$reqHash = ((Get-FileHash requirements.txt).Hash + (Get-FileHash requirements-dev.txt).Hash)
$oldHash = if (Test-Path $stamp) { (Get-Content $stamp -Raw).Trim() } else { "" }
if ($reqHash -ne $oldHash) {
    Write-Host "Installing Python packages (first run or requirements changed)..." -ForegroundColor Cyan
    & $venvPython -m pip install -q --upgrade pip
    & $venvPython -m pip install -q -r requirements-dev.txt
    if ($LASTEXITCODE -ne 0) { Write-Host "pip install failed." -ForegroundColor Red; exit 1 }
    Set-Content -Path $stamp -Value $reqHash -Encoding ascii
}

# --- 3. environment ---------------------------------------------------------
function Read-DotEnvValue([string]$Name) {
    if (-not (Test-Path ".env")) { return "" }
    $line = Get-Content ".env" | Where-Object { $_ -match "^\s*$Name\s*=" } | Select-Object -First 1
    if (-not $line) { return "" }
    return ($line -replace "^\s*$Name\s*=\s*", "").Trim().Trim('"').Trim("'")
}

$env:PYTHONIOENCODING = "utf-8"

if ($Production) {
    Write-Host "PRODUCTION mode: .env is used as-is (production database, live Telegram bot)." -ForegroundColor Yellow
    Write-Host "Stop the deployed Telegram worker first, or the two bots will fight over updates." -ForegroundColor Yellow
    $answer = Read-Host "Type PROD to continue"
    if ($answer -ne "PROD") { Write-Host "Cancelled."; exit 1 }
} else {
    $env:APP_ENV = "development"
    $env:DATABASE_URL = "sqlite:///./smc_local.db"
    $env:REDIS_URL = ""
    $env:RATELIMIT_STORAGE_URI = "memory://"
    $env:SMTP_HOST = ""          # no alert e-mails from a local machine
    $localBot = $env:LOCAL_TELEGRAM_BOT_TOKEN
    if (-not $localBot) { $localBot = Read-DotEnvValue "LOCAL_TELEGRAM_BOT_TOKEN" }
    $botSource = "LOCAL_TELEGRAM_BOT_TOKEN (test bot)"
    $localBotMode = (Read-DotEnvValue "LOCAL_TELEGRAM_BOT").ToLower()
    if (-not $localBot -and $localBotMode -ne "off") {
        # No separate test bot: run the main bot from .env together with the website.
        $localBot = Read-DotEnvValue "TELEGRAM_BOT_TOKEN"
        $botSource = "TELEGRAM_BOT_TOKEN from .env"
    }
    if ($localBot) {
        $env:TELEGRAM_BOT_TOKEN = $localBot
        $env:TELEGRAM_BOT_ENABLED = "true"
        $botNote = "ON ($botSource, local database)"
        if ($botSource -like "TELEGRAM_BOT_TOKEN*") {
            Write-Host "Telegram: using your main bot locally. If the deployed Telegram worker is running with the same token, only one of them receives messages: stop it, or put a test bot in LOCAL_TELEGRAM_BOT_TOKEN. Set LOCAL_TELEGRAM_BOT=off in .env to start without the bot." -ForegroundColor Yellow
        }
    } else {
        $env:TELEGRAM_BOT_TOKEN = ""
        $env:TELEGRAM_BOT_ENABLED = "false"
        $botNote = "off (no TELEGRAM_BOT_TOKEN in .env, or LOCAL_TELEGRAM_BOT=off)"
    }
    # Database: local MySQL from .env (MYSQL_*) when it is running, otherwise SQLite.
    $dbLabel = "SQLite (smc_local.db)"
    $dotenvDbUrl = Read-DotEnvValue "DATABASE_URL"
    $isLocalUrl = $dotenvDbUrl -match '@(localhost|127\.0\.0\.1)[:/]'
    if (-not $dotenvDbUrl -and (Read-DotEnvValue "MYSQL_HOST")) {
        Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue   # let MYSQL_* in .env build it
        $ErrorActionPreference = "Continue"   # the helper reports problems on stderr
        $mysqlInfo = (& $venvPython scripts\local_mysql.py 2>&1 | ForEach-Object { "$_" }) -join " "
        $mysqlExit = $LASTEXITCODE
        $ErrorActionPreference = "Stop"
        switch ($mysqlExit) {
            0 { $dbLabel = "$mysqlInfo" }
            2 {
                Write-Host "$mysqlInfo - is MySQL installed and running? Using SQLite for now." -ForegroundColor Yellow
                $env:DATABASE_URL = "sqlite:///./smc_local.db"
            }
            default {
                Write-Host "$mysqlInfo" -ForegroundColor Red
                Write-Host "Fix MYSQL_USER / MYSQL_PASSWORD in .env and run again." -ForegroundColor Red
                exit 1
            }
        }
    } elseif ($dotenvDbUrl -and ($dotenvDbUrl.StartsWith("sqlite") -or $isLocalUrl)) {
        Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue   # local URL in .env: use it
        $dbLabel = $dotenvDbUrl -replace '://([^:@/]*):[^@]*@', '://$1:***@'
    }
    # (a remote DATABASE_URL in .env is never used in LOCAL mode; SQLite is used instead)

    Write-Host "LOCAL mode: database $dbLabel | Telegram: $botNote" -ForegroundColor Green

    # Create/upgrade the database once per target (predict/backtest/bot don't do it themselves).
    $dbStamp = Join-Path $PSScriptRoot ".venv\.local-db-ready"
    $stampOk = (Test-Path $dbStamp) -and ((Get-Content $dbStamp -Raw).Trim() -eq $dbLabel)
    if ($dbLabel.StartsWith("SQLite") -and -not (Test-Path "smc_local.db")) { $stampOk = $false }
    if (-not $stampOk) {
        Write-Host "Setting up the database tables ($dbLabel)..." -ForegroundColor Cyan
        & $venvPython run.py migrate
        if ($LASTEXITCODE -ne 0) { Write-Host "Database setup failed." -ForegroundColor Red; exit 1 }
        Set-Content -Path $dbStamp -Value $dbLabel -Encoding ascii
    }
}

# --- 4. run -----------------------------------------------------------------
if ($Command -eq "test") {
    & $venvPython -m pytest -q @Rest
} else {
    if ($Command -eq "bot" -and -not $env:TELEGRAM_BOT_TOKEN) {
        Write-Host "No bot token for local mode. Add LOCAL_TELEGRAM_BOT_TOKEN to .env (a separate test bot from BotFather)." -ForegroundColor Red
        exit 1
    }
    & $venvPython run.py $Command @Rest
}
exit $LASTEXITCODE
