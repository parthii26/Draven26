<#
.SYNOPSIS
    Create the backend virtual environment and install dependencies (Windows).

.DESCRIPTION
    Activate.ps1 only exists AFTER a venv has been created, so a fresh clone has
    nothing to activate. This script performs the one-time setup:

        1. check Python is 3.11+ (requirements.txt requires at least 3.11)
        2. create .venv
        3. install requirements.txt
        4. create the database

    It is idempotent: re-running reuses an existing .venv.

.EXAMPLE
    cd backend
    .\setup.ps1
#>
[CmdletBinding()]
param(
    [string]$Python = "python",
    # Skip pip install (useful when the dependencies are already present).
    [switch]$SkipDeps
)

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

function Write-Step($Number, $Text) { Write-Host "" ; Write-Host "[$Number] $Text" -ForegroundColor Cyan }
function Write-Ok($Text)            { Write-Host "    $Text" -ForegroundColor Green }
function Write-Warn($Text)          { Write-Host "    $Text" -ForegroundColor Yellow }

# --- 1. interpreter ---------------------------------------------------------
Write-Step 1 "Checking Python"

$versionText = & $Python -c "import sys; print('%d.%d.%d' % sys.version_info[:3])" 2>$null
if ($LASTEXITCODE -ne 0 -or -not $versionText) {
    throw "Could not run '$Python'. Install Python 3.11 or newer and put it on PATH, or pass -Python <path-to-python.exe>."
}

$parts = $versionText.Split(".")
$major = [int]$parts[0]
$minor = [int]$parts[1]
if ($major -lt 3 -or ($major -eq 3 -and $minor -lt 11)) {
    throw "Python $versionText found, but 3.11 or newer is required."
}
Write-Ok "Python $versionText"

# --- 2. virtual environment -------------------------------------------------
Write-Step 2 "Creating .venv"

if (Test-Path ".venv\Scripts\python.exe") {
    Write-Ok ".venv already exists - reusing it"
} else {
    & $Python -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "Creating the virtual environment failed." }
    Write-Ok "created .venv"
}

$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    throw ".venv\Scripts\python.exe is missing. The environment looks incomplete; delete .venv and re-run."
}

# --- 3. dependencies --------------------------------------------------------
if (-not $SkipDeps) {
    Write-Step 3 "Installing dependencies (first run takes a few minutes)"
    & $venvPython -m pip install --upgrade pip --quiet
    & $venvPython -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw "pip install -r requirements.txt failed. Scroll up for the failing package." }
    Write-Ok "dependencies installed"
} else {
    Write-Step 3 "Skipping dependencies (-SkipDeps)"
}

# --- 4. database ------------------------------------------------------------
Write-Step 4 "Creating the database schema"
& $venvPython cli.py init-db
if ($LASTEXITCODE -ne 0) { throw "cli.py init-db failed." }

Write-Host ""
Write-Host "Setup complete." -ForegroundColor Green

$nextSteps = @"
Next, activate the environment in this PowerShell window:

    .\.venv\Scripts\Activate.ps1

If PowerShell blocks that with an execution-policy error, allow it for this
window only (no permanent change):

    Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass

Then provision the credential key and store your Gemini key:

    python cli.py provision-key
    python cli.py set-credential
"@

Write-Host $nextSteps -ForegroundColor Gray
