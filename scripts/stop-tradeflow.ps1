$RepoRoot = Split-Path -Parent $PSScriptRoot
$ProcessFile = Join-Path $RepoRoot ".tmp\launcher\processes.json"

if (-not (Test-Path $ProcessFile)) { exit 0 }

try {
    $processes = Get-Content $ProcessFile -Raw | ConvertFrom-Json
    foreach ($entry in @(
        @{ Id = $processes.frontendPid; Started = $processes.frontendStartTimeUtc },
        @{ Id = $processes.backendPid; Started = $processes.backendStartTimeUtc }
    )) {
        $process = if ($entry.Id) { Get-Process -Id $entry.Id -ErrorAction SilentlyContinue }
        if ($process -and $entry.Started -and $process.StartTime.ToUniversalTime().ToString("o") -eq $entry.Started) {
            & taskkill.exe /PID $entry.Id /T /F | Out-Null
        }
    }
} finally {
    Remove-Item -LiteralPath $ProcessFile -Force -ErrorAction SilentlyContinue
}
