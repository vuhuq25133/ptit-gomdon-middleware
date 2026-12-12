# Khoi dong toan bo He thong Gom don Da nen tang bang 1 lenh
param(
    [switch]$NoTunnel,
    [switch]$NoZalo,
    [switch]$NoBrowser,
    [string]$NgrokDomain = ""
)

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$RepoDir      = Split-Path $PSScriptRoot -Parent
$WorkspaceDir = Split-Path $RepoDir -Parent
$MwDir        = Join-Path $RepoDir "middleware"
$ZaloDir      = Join-Path $RepoDir "zalo-bridge"
$BeDir        = Join-Path $WorkspaceDir "ptit-gomdon-web\backend"
$FeDir        = Join-Path $WorkspaceDir "ptit-gomdon-web\frontend"
$EnvFile      = Join-Path $MwDir ".env"

function Test-PortOpen {
    param([int]$Port)
    try {
        $tcp = New-Object System.Net.Sockets.TcpClient
        $ar  = $tcp.BeginConnect("127.0.0.1", $Port, $null, $null)
        $ok  = $ar.AsyncWaitHandle.WaitOne(300, $false)
        if ($ok) { $tcp.EndConnect($ar) }
        $tcp.Close()
        return $ok
    } catch {
        return $false
    }
}

function Wait-Port {
    param([int]$Port, [string]$Label, [int]$TimeoutSec = 30)
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        if (Test-PortOpen -Port $Port) {
            Write-Host "  [OK] $Label (port $Port)" -ForegroundColor Green
            return $true
        }
        Start-Sleep -Milliseconds 500
    }
    Write-Host "  [WARN] $Label (port $Port) chua phan hoi sau ${TimeoutSec}s" -ForegroundColor Yellow
    return $false
}

# Doc domain ngrok co dinh tu middleware/.env neu khong truyen tham so
if (-not $NgrokDomain -and (Test-Path $EnvFile)) {
    $line = Get-Content $EnvFile | Where-Object { $_ -match '^WEBHOOK_BASE_URL=' } | Select-Object -First 1
    if ($line) {
        $NgrokDomain = ($line -replace '^WEBHOOK_BASE_URL=', '').Trim() -replace '^https?://', '' -replace '/.*$', ''
    }
}
if (-not $NgrokDomain) {
    $NgrokDomain = "wackiness-cauterize-scrutiny.ngrok-free.dev"
}

Write-Host ""
Write-Host "=== GOMDON HUB - ONE-CLICK STARTUP ===" -ForegroundColor Cyan

# 1. Kiem tra Docker Desktop va bat ha tang (PostgreSQL, Redis, RabbitMQ, pgweb)
Write-Host "[1/3] Khoi dong ha tang Docker (Postgres, Redis, RabbitMQ, pgweb)..." -ForegroundColor White
$null = docker info 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Host "[ERR] Docker Desktop chua chay. Hay mo Docker Desktop truoc roi chay lai .\bin\start-all.ps1" -ForegroundColor Red
    return
}

Push-Location $MwDir
try {
    docker compose up -d
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[ERR] docker compose up -d that bai" -ForegroundColor Red
        return
    }
} finally {
    Pop-Location
}

Wait-Port -Port 5432 -Label "PostgreSQL" -TimeoutSec 30 | Out-Null
Wait-Port -Port 6379 -Label "Redis"      -TimeoutSec 20 | Out-Null
Wait-Port -Port 5672 -Label "RabbitMQ"   -TimeoutSec 30 | Out-Null

# 2. Chuan bi danh sach dich vu can mo (bo qua neu cong da chay)
Write-Host "[2/3] Khoi dong cac dich vu ung dung..." -ForegroundColor White

$workerRunning = $null -ne (Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like "*order_consumer*" })
$ngrokRunning  = $null -ne (Get-Process -Name ngrok -ErrorAction SilentlyContinue)

$tabs = @()
$hasWebBe = Test-Path $BeDir
$hasWebFe = Test-Path $FeDir

if (-not (Test-PortOpen 8000)) {
    $tabs += @{ Title = "FastAPI :8000"; Dir = $MwDir; Cmd = "& '.\.venv\Scripts\python.exe' -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload" }
} else { Write-Host "  [SKIP] FastAPI :8000 da chay san" -ForegroundColor DarkGray }

if (-not (Test-PortOpen 8001)) {
    $tabs += @{ Title = "VietShip :8001"; Dir = $MwDir; Cmd = "& '.\.venv\Scripts\python.exe' mock_vietship.py" }
} else { Write-Host "  [SKIP] VietShip :8001 da chay san" -ForegroundColor DarkGray }

if (-not $workerRunning) {
    $tabs += @{ Title = "Worker (MQ)"; Dir = $MwDir; Cmd = "& '.\.venv\Scripts\python.exe' -m app.workers.order_consumer" }
} else { Write-Host "  [SKIP] Worker order_consumer da chay san" -ForegroundColor DarkGray }

$nodeDir = $null
$nodeCmd = Get-Command node.exe -ErrorAction SilentlyContinue
if ($nodeCmd) {
    $nodeDir = Split-Path $nodeCmd.Source -Parent
} elseif (Test-Path "C:\Program Files\nodejs\node.exe") {
    $nodeDir = "C:\Program Files\nodejs"
}
$nodePrefix = if ($nodeDir) { "`$env:PATH = '$nodeDir;' + `$env:PATH; " } else { "" }

if (-not $NoZalo -and (Test-Path $ZaloDir)) {
    if (-not (Test-PortOpen 5000)) {
        $tabs += @{ Title = "Zalo :5000"; Dir = $ZaloDir; Cmd = "${nodePrefix}npm start" }
    } else { Write-Host "  [SKIP] Zalo Bridge :5000 da chay san" -ForegroundColor DarkGray }
}

if ($hasWebBe) {
    if (-not (Test-PortOpen 4000)) {
        $tabs += @{ Title = "Web BFF :4000"; Dir = $BeDir; Cmd = "${nodePrefix}npm run dev" }
    } else { Write-Host "  [SKIP] Web BFF :4000 da chay san" -ForegroundColor DarkGray }
} else { Write-Host "  [WARN] Khong thay thu muc ptit-gomdon-web\backend (bo qua Web BFF)" -ForegroundColor Yellow }

if ($hasWebFe) {
    if (-not (Test-PortOpen 3000)) {
        $tabs += @{ Title = "Web FE :3000"; Dir = $FeDir; Cmd = "${nodePrefix}npm run dev" }
    } else { Write-Host "  [SKIP] Web FE :3000 da chay san" -ForegroundColor DarkGray }
} else { Write-Host "  [WARN] Khong thay thu muc ptit-gomdon-web\frontend (bo qua Web FE)" -ForegroundColor Yellow }

if (-not $NoTunnel) {
    if (-not $ngrokRunning) {
        if (Get-Command ngrok -ErrorAction SilentlyContinue) {
            $tabs += @{ Title = "ngrok :8000"; Dir = $RepoDir; Cmd = "ngrok http --domain=$NgrokDomain 8000" }
        } else {
            Write-Host "  [WARN] Khong tim thay lenh ngrok trong PATH (bo qua tab Tunnel)" -ForegroundColor Yellow
        }
    } else { Write-Host "  [SKIP] ngrok da chay san" -ForegroundColor DarkGray }
}

if ($tabs.Count -gt 0) {
    $psExe = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
    $wtCmd = Get-Command wt.exe -ErrorAction SilentlyContinue
    if ($wtCmd) {
        $wtSegments = @()
        foreach ($t in $tabs) {
            $escapedCmd = $t.Cmd.Replace('"', '\"').Replace(';', '\;')
            $wtSegments += "new-tab --title `"$($t.Title)`" -d `"$($t.Dir)`" -- `"$psExe`" -NoExit -Command `"$escapedCmd`""
        }
        $wtArgs = "-w GomDonHub " + ($wtSegments -join " ; ")
        Start-Process -FilePath $wtCmd.Source -ArgumentList $wtArgs
    } else {
        foreach ($t in $tabs) {
            Start-Process -FilePath $psExe -WorkingDirectory $t.Dir -ArgumentList @("-NoExit", "-Command", $t.Cmd)
        }
    }
}

# 3. Doi dich vu san sang va in bang URL truy cap
Write-Host "[3/3] Kiem tra trang thai cac dich vu..." -ForegroundColor White
Wait-Port -Port 8000 -Label "FastAPI Gateway" -TimeoutSec 20 | Out-Null
Wait-Port -Port 8001 -Label "VietShip Mock"   -TimeoutSec 15 | Out-Null
if ($hasWebBe)      { Wait-Port -Port 4000 -Label "Web Backend BFF" -TimeoutSec 20 | Out-Null }
if ($hasWebFe)      { Wait-Port -Port 3000 -Label "Web Frontend"    -TimeoutSec 20 | Out-Null }
if (-not $NoZalo)   { Wait-Port -Port 5000 -Label "Zalo Bridge"     -TimeoutSec 15 | Out-Null }
if (-not $NoTunnel) { Wait-Port -Port 4040 -Label "ngrok Inspector" -TimeoutSec 10 | Out-Null }

Write-Host ""
Write-Host "=== HE THONG DA SAN SANG ===" -ForegroundColor Green
if ($hasWebFe) { Write-Host "  Web Hub (3 cot):   http://localhost:3000" }
Write-Host "  Landing Page:      http://127.0.0.1:8000/"
Write-Host "  FastAPI Docs:      http://127.0.0.1:8000/docs"
Write-Host "  VietShip Mock:     http://127.0.0.1:8001/api/v1/orders"
Write-Host "  Zalo QR Login:     http://127.0.0.1:5000/zalo/qr"
Write-Host "  RabbitMQ UI:       http://localhost:15672"
Write-Host "  pgweb (Postgres):  http://localhost:8081"
if (-not $NoTunnel) {
    Write-Host "  Webhook URL:       https://$NgrokDomain/inbound/facebook/webhook"
    Write-Host "  ngrok Inspector:   http://127.0.0.1:4040"
}
Write-Host ""
Write-Host "Dung toan bo dich vu bang lenh: .\bin\stop-all.ps1" -ForegroundColor DarkGray

if (-not $NoBrowser -and $hasWebFe -and (Test-PortOpen 3000)) {
    Start-Process "http://localhost:3000"
}
