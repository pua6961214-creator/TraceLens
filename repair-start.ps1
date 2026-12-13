$ErrorActionPreference = 'Stop'
$state = Join-Path $PSScriptRoot 'data'
$pidFile = Join-Path $state 'repair-worker.pid'
$heartbeat = Join-Path $state 'repair-queue\worker.heartbeat'
$worker = Join-Path $PSScriptRoot 'python\sandbox_worker.py'
New-Item -ItemType Directory -Path $state -Force | Out-Null

function Test-RepairHeartbeat([int]$owner) {
    try {
        $age = [DateTime]::UtcNow - (Get-Item -LiteralPath $heartbeat).LastWriteTimeUtc
        return ($age.TotalSeconds -lt 12 -and (Get-Content -LiteralPath $heartbeat -First 1) -eq [string]$owner)
    } catch {
        return $false
    }
}
if (Test-Path -LiteralPath $pidFile) {
    $parts = (Get-Content -LiteralPath $pidFile -First 1).Split(' ')
    $prior = Get-Process -Id ([int]$parts[0]) -ErrorAction SilentlyContinue
    if ($prior -and $prior.StartTime.Ticks -eq [long]$parts[1] -and $prior.ProcessName -in 'python','python3') {
        if (Test-RepairHeartbeat $prior.Id) {
            Write-Output "TraceLens Docker worker online (PID $($prior.Id))."
            return
        }
        throw 'The repair worker is present but not ready. Check data/repair-worker.err and run repair-stop.ps1 before restarting it.'
    }
}
$interpreter = & py.exe -3.11 -c 'import sys; print(sys.executable)'
if ($LASTEXITCODE -ne 0 -or !$interpreter -or !(Test-Path -LiteralPath $interpreter)) {
    throw 'Python 3.11 and the Windows py launcher are required.'
}
$params = '-IB "' + $worker + '"'
$proc = Start-Process -FilePath $interpreter -WindowStyle Hidden -ArgumentList $params -WorkingDirectory $PSScriptRoot -RedirectStandardOutput (Join-Path $state 'repair-worker.out') -RedirectStandardError (Join-Path $state 'repair-worker.err') -PassThru
"$($proc.Id) $($proc.StartTime.Ticks)" | Set-Content -Encoding ascii -LiteralPath $pidFile
for ($i=0; $i -lt 65; $i++) {
    Start-Sleep -Milliseconds 200
    if ($proc.HasExited) { break }
    if (Test-RepairHeartbeat $proc.Id) {
        Write-Output "TraceLens Docker worker ready (PID $($proc.Id))."
        return
    }
}
throw 'Docker worker unavailable. Start Docker in TraceLensLab, ensure eclipse-temurin:21-jdk-alpine is present, and check data/repair-worker.err.'
