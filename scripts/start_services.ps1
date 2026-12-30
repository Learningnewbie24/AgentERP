$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot

if (Get-Service "postgresql-x64-19" -ErrorAction SilentlyContinue) {
    Start-Service "postgresql-x64-19"
}

$Ollama = Get-Command ollama -ErrorAction SilentlyContinue
if ($Ollama) {
    Start-Process $Ollama.Source
}

$OdooPython = "C:\Program Files\Odoo 20.0.20261227\python\python.exe"
$OdooBin = "C:\Program Files\Odoo 20.0.20261227\server\odoo-bin"
if ((Test-Path $OdooPython) -and (Test-Path $OdooBin)) {
    $Config = Join-Path $ProjectRoot "odoo.conf"
    if (-not (Test-Path $Config)) {
        throw "Missing $Config"
    }
    Start-Process $OdooPython -ArgumentList "`"$OdooBin`" -c `"$Config`""
}
