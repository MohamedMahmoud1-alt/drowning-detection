#Requires -Version 5.1
<#
  Windows twin of up.sh: from a fresh clone to a workflow that answers its webhook.

    powershell -ExecutionPolicy Bypass -File .\up.ps1
    powershell -ExecutionPolicy Bypass -File .\up.ps1 -NoImport

  It does the same checks as up.sh and prints the same next steps, so the two
  stay honest about each other: required values in .env, Docker Desktop running,
  the port free, n8n healthy, the workflow imported and active. If you change a
  check here, change it there too.

  Docker is the only mode on Windows on purpose. The npx path in up.sh needs a
  Postgres installed and configured by hand, which is more work than installing
  Docker Desktop and is the kind of setup that breaks quietly later.
#>
[CmdletBinding()]
param(
    [switch]$NoImport
)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

function Say  { param([string]$Message) Write-Host ''; Write-Host $Message }
function Warn { param([string]$Message) Write-Host ''; Write-Host "! $Message" -ForegroundColor Yellow }
function Die  { param([string]$Message) Write-Host ''; Write-Host "  x $Message" -ForegroundColor Red; exit 1 }

function Get-EnvValue {
    param([string]$Key)
    if (-not (Test-Path -LiteralPath '.env')) { return '' }
    $pattern = '^\s*' + [regex]::Escape($Key) + '\s*=(.*)$'
    foreach ($line in Get-Content -LiteralPath '.env') {
        if ($line -match $pattern) { return $Matches[1].Trim().Trim('"').Trim("'") }
    }
    return ''
}

function Test-Command {
    param([string]$Name)
    return [bool](Get-Command $Name -ErrorAction SilentlyContinue)
}

# ---------------------------------------------------------------- .env first
if (-not (Test-Path -LiteralPath '.env')) {
    Copy-Item -LiteralPath 'env.template' -Destination '.env'
    Say 'Wrote deploy\.env from the template. Fill in these six, then run this again:'
    Write-Host @'

  LIFEGUARD_CHAT_ID     the lifeguard's Telegram chat id
  SUPERVISOR_CHAT_ID    your own chat id (the escalation)
  SUPERVISOR_EMAIL      where the escalation and the closing report go
  ACK_SIGNING_SECRET    node -e "console.log(require('crypto').randomBytes(32).toString('base64url'))"
  N8N_ENCRYPTION_KEY    node -e "console.log(require('crypto').randomBytes(32).toString('hex'))"
  TELEGRAM_BOT_TOKEN    the bot the alerts come from (the poller needs it too)

  Leave ESCALATION_WINDOW_SEC at 15 unless you have read the latency table in
  ..\README.md. Leave N8N_API_KEY empty for now; create it in the n8n UI after
  the first start and put it here, then run this again.
'@
    exit 0
}

# ------------------------------------------------------------------ preflight
# Starting with an empty chat id produces a workflow whose first alert fails for
# a reason that looks unrelated, so stop here instead.
$missing = @()
foreach ($key in @('LIFEGUARD_CHAT_ID', 'SUPERVISOR_CHAT_ID', 'SUPERVISOR_EMAIL',
                   'ACK_SIGNING_SECRET', 'N8N_ENCRYPTION_KEY', 'TELEGRAM_BOT_TOKEN')) {
    if ([string]::IsNullOrWhiteSpace((Get-EnvValue $key))) { $missing += $key }
}
if ($missing.Count -gt 0) {
    Warn 'these are still empty in deploy\.env:'
    foreach ($key in $missing) { Write-Host "    $key" -ForegroundColor Yellow }
    Die 'fill them in and run this again'
}

if ((Get-EnvValue 'ACK_SIGNING_SECRET').Length -lt 17) {
    Warn 'ACK_SIGNING_SECRET is short; use 32+ characters (it signs the ACK button)'
}
if ([string]::IsNullOrWhiteSpace((Get-EnvValue 'N8N_API_KEY')) -and
    ([string]::IsNullOrWhiteSpace((Get-EnvValue 'N8N_EMAIL')) -or
     [string]::IsNullOrWhiteSpace((Get-EnvValue 'N8N_PASSWORD')))) {
    Warn 'no N8N_API_KEY and no N8N_EMAIL / N8N_PASSWORD: the import will not be able to authenticate.'
    Warn 'Start n8n, create an API key in Settings -> n8n API, put it in .env, then run this again.'
}

if (-not (Test-Command 'docker')) {
    Die 'docker is not on PATH. Install Docker Desktop, start it, and open a new PowerShell window.'
}
try {
    docker version --format '{{.Server.Version}}' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'server not reachable' }
} catch {
    Die 'Docker Desktop is installed but not running. Start it, wait for the whale to settle, and run this again.'
}
try {
    docker compose version | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'compose missing' }
} catch {
    Die 'docker compose is not available. Update Docker Desktop.'
}

$port = Get-EnvValue 'N8N_PORT'
if ([string]::IsNullOrWhiteSpace($port)) { $port = '5678' }
$n8nUrl = Get-EnvValue 'N8N_URL'
if ([string]::IsNullOrWhiteSpace($n8nUrl)) { $n8nUrl = "http://localhost:$port" }
$n8nUrl = $n8nUrl.TrimEnd('/')

# ------------------------------------------------------------------- start it
$running = (& docker compose ps -q n8n 2>$null)
if ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace($running)) {
    Say 'n8n is already running (docker); leaving it up.'
} else {
    $inUse = $false
    if (Test-Command 'Get-NetTCPConnection') {
        $inUse = [bool](Get-NetTCPConnection -LocalPort ([int]$port) -State Listen -ErrorAction SilentlyContinue)
    }
    if ($inUse) {
        Die "port $port is already in use by something else.`n    Set N8N_PORT=5679 in .env, or stop the process using it (netstat -ano | findstr :$port)."
    }
    Say 'Starting n8n, Postgres and the Telegram poller with docker compose ...'
    docker compose up -d
    if ($LASTEXITCODE -ne 0) { Die 'docker compose up failed; read its output above.' }
}

# --------------------------------------------------------------- wait for it
$waitMax = 120
if (-not [string]::IsNullOrWhiteSpace((Get-EnvValue 'N8N_WAIT_SEC'))) {
    $waitMax = [int](Get-EnvValue 'N8N_WAIT_SEC')
}
Say "Waiting for n8n on $n8nUrl (up to ${waitMax}s) ..."
$waited = 0
$up = $false
while ($waited -lt $waitMax) {
    try {
        $response = Invoke-WebRequest -Uri "$n8nUrl/healthz" -UseBasicParsing -TimeoutSec 5
        if ($response.StatusCode -ge 200 -and $response.StatusCode -lt 300) { $up = $true; break }
    } catch {
        # not up yet
    }
    Start-Sleep -Seconds 5
    $waited += 5
    if ($waited % 30 -eq 0) { Write-Host "  ... ${waited}s" }
}
if (-not $up) {
    Warn "n8n did not answer /healthz after ${waitMax}s."
    Warn 'last lines of the n8n container log:'
    docker compose logs --tail 20 n8n
    Die 'giving up'
}
Say "n8n is up after ${waited}s."

# --------------------------------------------------------------------- import
if (-not $NoImport) {
    if (-not (Test-Command 'node')) {
        Warn 'node is not on PATH, so the workflow cannot be imported automatically.'
        Warn 'Install Node.js 22 LTS, then run: node import-workflow.mjs'
        Warn 'Or import it by hand: n8n -> Workflows -> Import from File -> workflows\drowning-incident-alert.json'
    } else {
        $env:N8N_URL = $n8nUrl
        node import-workflow.mjs
        if ($LASTEXITCODE -ne 0) {
            Warn 'the import failed; the message above says why.'
            Warn 'The hand-import path always works: n8n -> Workflows -> Import from File.'
        }
    }
}

# ----------------------------------------------------------------------- next
$poller = (& docker compose ps -q poller 2>$null)
Say 'Next:'
Write-Host @"

  1. Open $n8nUrl and finish the owner account if you have not.
  2. Attach the four credentials the import listed (each node's note names its
     own). Google Sheets and Gmail also need an OAuth client whose redirect URL
     is  http://localhost:$port/rest/oauth2-credential/callback
  3. Create the sheet (README step 5), put its id in .env, then
     docker compose up -d
  4. Fire a synthetic incident:

       node smoke-test.mjs

     It prints what you should see on your phone, in order. When you tap the
     button, watch it arrive:  docker compose logs -f poller
"@

if ([string]::IsNullOrWhiteSpace($poller)) {
    Warn 'the Telegram poller container is not running: button taps will not reach the workflow.'
    Warn 'Start it: docker compose up -d poller'
} else {
    Say 'The Telegram poller is running, so a tap on the alert button reaches the workflow.'
}
