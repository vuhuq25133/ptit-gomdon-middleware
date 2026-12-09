# Dừng toàn bộ dịch vụ ứng dụng (thêm -StopDocker để tắt luôn container Docker)
param(
    [switch]$StopDocker
)

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$RepoDir = $PSScriptRoot
$MwDir   = Join-Path $RepoDir "middleware"

Write-Host ""
Write-Host "=== GOMDON HUB — DUNG HE THONG ===" -ForegroundColor Yellow

$killed = New-Object System.Collections.Generic.HashSet[int]

function Stop-ProcessTreeById {
    param([int]$TargetPid, [string]$Label)
    if ($TargetPid -le 0 -or $killed.Contains($TargetPid)) { return }
    try {
        taskkill /PID $TargetPid /T /F > $null 2>&1
        [void]$killed.Add($TargetPid)
        Write-Host "  [STOP] $Label (PID $TargetPid)" -ForegroundColor Green
    } catch {
        Write-Host "  [SKIP] Không thể dừng $Label (PID $TargetPid)" -ForegroundColor DarkGray
    }
}

# 1. Dừng các dịch vụ đang mở cổng ứng dụng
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

# 2. Dừng Worker và tiến trình dev còn sót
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

# 3. Dừng ngrok tunnel
$ngrokProcs = Get-Process -Name ngrok -ErrorAction SilentlyContinue
foreach ($np in $ngrokProcs) {
    Stop-ProcessTreeById -TargetPid $np.Id -Label "ngrok"
}

# 4. Tắt Docker container nếu có cờ -StopDocker
if ($StopDocker) {
    Write-Host "Đang dừng hạ tầng Docker (docker compose down)..." -ForegroundColor White
    Push-Location $MwDir
    try {
        docker compose down
    } finally {
        Pop-Location
    }
} else {
    Write-Host "  [INFO] Giữ nguyên container Docker (Postgres/Redis/RabbitMQ). Dùng '.\stop-all.ps1 -StopDocker' nếu muốn tắt hẳn." -ForegroundColor DarkGray
}

Write-Host "=== HOAN TAT ===" -ForegroundColor Cyan
