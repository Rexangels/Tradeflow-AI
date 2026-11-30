$ErrorActionPreference = "SilentlyContinue"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$BackendDir = Join-Path $RepoRoot "backend"
$FrontendDir = Join-Path $RepoRoot "frontend"
$LogDir = Join-Path $RepoRoot ".tmp\launcher"
$PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$ApiHealthUrl = "http://127.0.0.1:4000/api/v1/health"
$WebUrl = "http://localhost:3000"

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

function Test-UrlReady([string]$Url) {
    try {
        $resp = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2
        return ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 500)
    } catch {
        return $false
    }
}

# 1. Start Django backend silently if not already running
if (-not (Test-UrlReady $ApiHealthUrl)) {
    if (-not (Test-Path $PythonExe)) {
        $PythonExe = "python"
    }
    $backendOut = Join-Path $LogDir "backend.out.log"
    $backendErr = Join-Path $LogDir "backend.err.log"
    Start-Process -FilePath $PythonExe `
        -ArgumentList "manage.py", "migrate", "--noinput" `
        -WorkingDirectory $BackendDir `
        -WindowStyle Hidden `
        -Wait
    Start-Process -FilePath $PythonExe `
        -ArgumentList "manage.py", "runserver", "127.0.0.1:4000", "--noreload" `
        -WorkingDirectory $BackendDir `
        -WindowStyle Hidden `
        -RedirectStandardOutput $backendOut `
        -RedirectStandardError $backendErr
}

# 2. Start Frontend silently if not already running (uses fast production preview if built)
if (-not (Test-UrlReady $WebUrl)) {
    $distIndex = Join-Path $FrontendDir "dist\index.html"
    $npmCmd = if (Test-Path $distIndex) {
        "npm run preview --workspace @tradeflow/web -- --port 3000 --host 127.0.0.1"
    } else {
        "npm run dev:web"
    }
    $webOut = Join-Path $LogDir "frontend.out.log"
    $webErr = Join-Path $LogDir "frontend.err.log"
    Start-Process -FilePath "cmd.exe" `
        -ArgumentList "/c", $npmCmd `
        -WorkingDirectory $RepoRoot `
        -WindowStyle Hidden `
        -RedirectStandardOutput $webOut `
        -RedirectStandardError $webErr
}

# 3. Wait up to 20 seconds for both services to be ready
for ($i = 0; $i -lt 40; $i++) {
    if ((Test-UrlReady $ApiHealthUrl) -and (Test-UrlReady $WebUrl)) {
        break
    }
    Start-Sleep -Milliseconds 500
}

# 4. Launch as a standalone app window (Chrome or Edge --app mode, fallback to default browser)
$browserCandidates = @(
    "${env:ProgramFiles}\Google\Chrome\Application\chrome.exe",
    "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
    "${env:LocalAppData}\Google\Chrome\Application\chrome.exe",
    "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
    "${env:ProgramFiles}\Microsoft\Edge\Application\msedge.exe"
)

$browser = $browserCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($browser) {
    Start-Process -FilePath $browser -ArgumentList "--app=$WebUrl"
} else {
    Start-Process $WebUrl
}
