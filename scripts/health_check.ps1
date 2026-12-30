$ErrorActionPreference = "Continue"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

$failed = $false

$Postgres = Get-Service "postgresql-x64-19" -ErrorAction SilentlyContinue
if ($Postgres -and $Postgres.Status -eq "Running") {
    Write-Host "PostgreSQL: healthy"
} else {
    Write-Host "PostgreSQL: unavailable"
    $failed = $true
}

try {
    $tcp = New-Object System.Net.Sockets.TcpClient
    $connected = $tcp.ConnectAsync("127.0.0.1", 8069).Wait(5000)
    $tcp.Dispose()
    if ($connected) {
        Write-Host "Odoo: healthy"
    } else {
        throw "Odoo port 8069 did not accept a connection"
    }
} catch {
    Write-Host "Odoo: unavailable"
    $failed = $true
}

try {
    $null = Invoke-RestMethod "http://127.0.0.1:11434/api/tags" -TimeoutSec 5
    Write-Host "Ollama: healthy"
} catch {
    Write-Host "Ollama: unavailable"
    $failed = $true
}

if ($failed) { exit 1 }
exit 0
