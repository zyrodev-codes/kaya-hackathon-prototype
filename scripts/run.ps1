# One command start for Windows:  .\scripts\run.ps1   (extra arguments go to main.py, e.g. .\scripts\run.ps1 --port 8080)
# Creates .venv, installs the pinned requirements, creates .env from .env.example if missing, then starts Amber at http://localhost:8000
# Use -SetupOnly to install and stop without starting the server.
param(
    [switch]$SetupOnly,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$AmberArgs
)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

function Find-Python {
    $candidates = @(@("py", "-3.13"), @("py", "-3.12"), @("py", "-3.11"), @("python3"), @("python"))
    foreach ($c in $candidates) {
        if (-not (Get-Command $c[0] -ErrorAction SilentlyContinue)) { continue }
        $extra = @(); if ($c.Count -gt 1) { $extra = $c[1..($c.Count - 1)] }
        & $c[0] @extra -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) { return ,$c }
    }
    return $null
}

$venvPython = Join-Path ".venv" "Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    $found = Find-Python
    if (-not $found) { throw "Amber needs Python 3.11 or newer. Install it from python.org and run this again." }
    $extra = @(); if ($found.Count -gt 1) { $extra = $found[1..($found.Count - 1)] }
    Write-Host "Creating .venv"
    & $found[0] @extra -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "Could not create the virtual environment." }
}

$stamp = Join-Path ".venv" ".requirements.sha"
$now = (Get-FileHash requirements.txt -Algorithm SHA256).Hash
if (-not (Test-Path $stamp) -or ((Get-Content $stamp -Raw).Trim() -ne $now)) {
    Write-Host "Installing the pinned requirements"
    & $venvPython -m pip install --quiet --disable-pip-version-check -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw "Installing the requirements failed." }
    Set-Content -Path $stamp -Value $now
}

if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "Created .env from .env.example. It has no key in it, so Amber runs without a model. Add GEMINI_API_KEY there to use one."
}

if ($SetupOnly) {
    Write-Host "Setup finished (-SetupOnly, not starting the server)."
    exit 0
}

Write-Host "Starting Amber (open http://localhost:8000 unless you passed --port; Ctrl+C to stop)"
& $venvPython main.py @AmberArgs
exit $LASTEXITCODE
