# Dung toan bo dich vu ung dung (them -StopDocker de tat luon container Docker)
param(
    [switch]$StopDocker
)

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$RepoDir = Split-Path $PSScriptRoot -Parent
$MwDir   = Join-Path $RepoDir "middleware"

Write-Host ""
Write-Host "=== GOMDON HUB - DUNG HE THONG ===" -ForegroundColor Yellow

$killed = New-Object System.Collections.Generic.HashSet[int]

function Stop-ProcessTreeById {
    param([int]$TargetPid, [string]$Label)
    if ($TargetPid -le 0 -or $killed.Contains($TargetPid)) { return }
    try {
        taskkill /PID $TargetPid /T /F > $null 2>&1
        [void]$killed.Add($TargetPid)
        Write-Host "  [STOP] $Label (PID $TargetPid)" -ForegroundColor Green
    } catch {
        Write-Host "  [SKIP] Khong the dung $Label (PID $TargetPid)" -ForegroundColor DarkGray
    }
}

# 1. Dung cac dich vu dang mo cong ung dung
$ports = @(
    @{ Port = 8000; Name = "FastAPI :8000" },
    @{ Port = 8001; Name = "VietShip Mock :8001" },
    @{ Port = 5000; Name = "Zalo Bridge :5000" },
    @{ Port = 4000; Name = "Web BFF :4000" },
    @{ Port = 3000; Name = "Web Frontend :3000" }
)

foreach ($p in $ports) {
    $conns = Get-NetTCPConnection -LocalPort $p.Port -State Listen -ErrorAction SilentlyContinue
    foreach ($c in $conns) {
        if ($c.OwningProcess -gt 0) {
            Stop-ProcessTreeById -TargetPid $c.OwningProcess -Label $p.Name
        }
    }
}

# 2. Dung Worker va tien trinh dev con sot
$extraProcs = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
    ($_.CommandLine -like "*order_consumer*") -or
    ($_.CommandLine -like "*mock_vietship.py*") -or
    ($_.CommandLine -like "*uvicorn app.main:app*") -or
    ($_.CommandLine -like "*ptit-gomdon-middleware\zalo-bridge*") -or
    ($_.CommandLine -like "*ptit-gomdon-web\backend*") -or
    ($_.CommandLine -like "*ptit-gomdon-web\frontend*")
}
foreach ($proc in $extraProcs) {
    if ($proc.ProcessId -ne $PID) {
        Stop-ProcessTreeById -TargetPid $proc.ProcessId -Label $proc.Name
    }
}

# 3. Dung ngrok tunnel
$ngrokProcs = Get-Process -Name ngrok -ErrorAction SilentlyContinue
foreach ($np in $ngrokProcs) {
    Stop-ProcessTreeById -TargetPid $np.Id -Label "ngrok"
}

# 4. Tat Docker container neu co co -StopDocker
if ($StopDocker) {
    Write-Host "Dang dung ha tang Docker (docker compose down)..." -ForegroundColor White
    Push-Location $MwDir
    try {
        docker compose down
    } finally {
        Pop-Location
    }
} else {
    Write-Host "  [INFO] Giu nguyen container Docker (Postgres/Redis/RabbitMQ). Dung '.\bin\stop-all.ps1 -StopDocker' neu muon tat han." -ForegroundColor DarkGray
}

Write-Host "=== HOAN TAT ===" -ForegroundColor Cyan
