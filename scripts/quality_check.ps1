$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    throw "Missing virtual environment at $Python"
}

& $Python -m pip check
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& $Python -m ruff check .
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& $Python -m ruff format --check .
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& $Python -m mypy src/agent_erp scripts
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& $Python -m pytest -v
exit $LASTEXITCODE
