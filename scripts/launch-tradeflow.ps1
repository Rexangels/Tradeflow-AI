$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$BackendDir = Join-Path $RepoRoot "backend"
$FrontendDir = Join-Path $RepoRoot "frontend"
$LogDir = Join-Path $RepoRoot ".tmp\launcher"
$PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$NpmCommand = Get-Command "npm.cmd" -ErrorAction SilentlyContinue
$ProcessFile = Join-Path $LogDir "processes.json"
$EnvFile = Join-Path $RepoRoot ".env"

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

# The desktop launcher should also open (or restore) the MT5 terminal used by the backend.
$mt5Process = Get-Process -Name "terminal64" -ErrorAction SilentlyContinue | Select-Object -First 1
$mt5Path = $null
if ($mt5Process) {
    try { $mt5Path = $mt5Process.Path } catch { }
}
if (-not $mt5Path -and (Test-Path $EnvFile)) {
    $mt5Line = Select-String -Path $EnvFile -Pattern '^\s*MT5_PATH\s*=' | Select-Object -First 1
    if ($mt5Line) {
        $mt5Path = ($mt5Line.Line -replace '^\s*MT5_PATH\s*=\s*', '').Trim().Trim('"').Trim("'")
    }
}
if (-not $mt5Path) {
    $mt5Path = @(
        (Join-Path $env:ProgramFiles "MetaTrader 5\terminal64.exe"),
        (Join-Path $env:ProgramFiles "Exness MT5 Terminal\terminal64.exe"),
        (Join-Path ${env:ProgramFiles(x86)} "MetaTrader 5\terminal64.exe")
    ) | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -First 1
}

if ($mt5Process -and $mt5Process.MainWindowHandle -ne [IntPtr]::Zero) {
    if (-not ('TradeFlowWindow' -as [type])) {
        Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class TradeFlowWindow {
    [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr window, int command);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr window);
}
"@
    }
    [TradeFlowWindow]::ShowWindowAsync($mt5Process.MainWindowHandle, 9) | Out-Null
    [TradeFlowWindow]::SetForegroundWindow($mt5Process.MainWindowHandle) | Out-Null
} elseif (-not $mt5Process -and $mt5Path -and (Test-Path -LiteralPath $mt5Path)) {
    $mt5Process = Start-Process -FilePath $mt5Path -PassThru
}

function Get-FreePort {
    $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
    $listener.Start()
    $port = ([System.Net.IPEndPoint]$listener.LocalEndpoint).Port
    $listener.Stop()
    return $port
}

function Test-UrlReady([string]$Url) {
    try {
        $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2
        return ($response.StatusCode -ge 200 -and $response.StatusCode -lt 500)
    } catch {
        return $false
    }
}

function Open-TradeFlowWindow([string]$Url) {
    $browserCandidates = @(
        "${env:ProgramFiles}\Google\Chrome\Application\chrome.exe",
        "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
        "${env:LocalAppData}\Google\Chrome\Application\chrome.exe",
        "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
        "${env:ProgramFiles}\Microsoft\Edge\Application\msedge.exe"
    )
    $browser = $browserCandidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
    if ($browser) {
        Start-Process -FilePath $browser -ArgumentList "--app=$Url", "--new-window"
    } else {
        Start-Process $Url
    }
}

$backendProcess = $null
$backendReused = $false

# Reuse healthy services from a previous partial launch to avoid orphaning or duplicating them.
if (Test-Path $ProcessFile) {
    try {
        $existing = Get-Content $ProcessFile -Raw | ConvertFrom-Json
        $backend = Get-Process -Id $existing.backendPid -ErrorAction Stop
        $backendMatches = $backend.StartTime.ToUniversalTime().ToString("o") -eq $existing.backendStartTimeUtc
        $backendPathMatches = [string]$existing.mt5Path -eq [string]$mt5Path
        $backendHealthy = $backendMatches -and $backendPathMatches -and (Test-UrlReady $existing.apiHealthUrl)
        if ($backendHealthy) {
            $frontend = Get-Process -Id $existing.frontendPid -ErrorAction SilentlyContinue
            $frontendMatches = $frontend -and ($frontend.StartTime.ToUniversalTime().ToString("o") -eq $existing.frontendStartTimeUtc)
            if ($frontendMatches -and (Test-UrlReady $existing.webUrl)) {
                Open-TradeFlowWindow $existing.webUrl
                exit 0
            }
            $backendProcess = $backend
            $backendReused = $true
            $apiPort = [int]$existing.apiPort
            $apiBase = "http://127.0.0.1:$apiPort"
            $apiHealthUrl = $existing.apiHealthUrl
        }
    } catch {
        # A stale manifest is replaced below.
    }
}

if (-not (Test-Path $PythonExe)) { $PythonExe = "python" }
if (-not $NpmCommand) {
    throw "TradeFlow frontend dependencies are unavailable. Install Node.js and run npm install in $RepoRoot"
}
$FrontendPackageJson = Join-Path $FrontendDir "package.json"
if (-not (Test-Path -LiteralPath $FrontendPackageJson)) {
    throw "Frontend package.json is missing at $FrontendPackageJson. Refusing to run npm in parent directory to prevent recursive launch."
}
$webPort = Get-FreePort
if (-not $backendReused) {
    $apiPort = Get-FreePort
    while ($webPort -eq $apiPort) { $apiPort = Get-FreePort }
    $apiBase = "http://127.0.0.1:$apiPort"
    $apiHealthUrl = "$apiBase/api/v1/health"
}
$webUrl = "http://127.0.0.1:$webPort"

$backendOut = Join-Path $LogDir "backend.out.log"
$backendErr = Join-Path $LogDir "backend.err.log"
$webOut = Join-Path $LogDir "frontend.out.log"
$webErr = Join-Path $LogDir "frontend.err.log"

if (-not $backendReused) {
    Start-Process -FilePath $PythonExe `
        -ArgumentList "manage.py", "migrate", "--noinput" `
        -WorkingDirectory $BackendDir `
        -WindowStyle Hidden `
        -Wait
    $previousMt5Path = $env:MT5_PATH
    if ($mt5Path) { $env:MT5_PATH = $mt5Path }
    try {
        $backendProcess = Start-Process -FilePath $PythonExe `
            -ArgumentList "manage.py", "runserver", "127.0.0.1:$apiPort", "--noreload" `
            -WorkingDirectory $BackendDir `
            -WindowStyle Hidden `
            -RedirectStandardOutput $backendOut `
            -RedirectStandardError $backendErr `
            -PassThru
    } finally {
        if ($previousMt5Path) { $env:MT5_PATH = $previousMt5Path } else { Remove-Item Env:MT5_PATH -ErrorAction SilentlyContinue }
    }
}

@(
    "@echo off",
    "set `"VITE_API_BASE_URL=$apiBase`"",
    "set `"TRADEFLOW_WEB_PORT=$webPort`"",
    "cd /d `"$FrontendDir`"",
    "call npm run dev -- --port $webPort --strictPort"
) | Set-Content -Path (Join-Path $LogDir "frontend-start.cmd") -Encoding ASCII
$frontendProcess = Start-Process -FilePath "cmd.exe" `
    -ArgumentList "/d /c frontend-start.cmd" `
    -WorkingDirectory $LogDir `
    -WindowStyle Hidden `
    -RedirectStandardOutput $webOut `
    -RedirectStandardError $webErr `
    -PassThru

@{
    backendPid = $backendProcess.Id
    frontendPid = $frontendProcess.Id
    backendStartTimeUtc = (Get-Process -Id $backendProcess.Id).StartTime.ToUniversalTime().ToString("o")
    frontendStartTimeUtc = (Get-Process -Id $frontendProcess.Id).StartTime.ToUniversalTime().ToString("o")
    apiPort = $apiPort
    webPort = $webPort
    mt5Path = $mt5Path
    apiHealthUrl = $apiHealthUrl
    webUrl = $webUrl
} | ConvertTo-Json | Set-Content -Path $ProcessFile

for ($attempt = 0; $attempt -lt 80; $attempt++) {
    if ((Test-UrlReady $apiHealthUrl) -and (Test-UrlReady $webUrl)) { break }
    Start-Sleep -Milliseconds 500
}

if (-not (Test-UrlReady $apiHealthUrl) -or -not (Test-UrlReady $webUrl)) {
    throw "TradeFlow did not start. See logs in $LogDir"
}

Open-TradeFlowWindow $webUrl
