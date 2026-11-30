$ErrorActionPreference = "SilentlyContinue"

foreach ($port in @(3000, 4000)) {
    $conns = Get-NetTCPConnection -LocalPort $port -State Listen
    foreach ($conn in $conns) {
        if ($conn.OwningProcess -gt 0) {
            Stop-Process -Id $conn.OwningProcess -Force
        }
    }
}
