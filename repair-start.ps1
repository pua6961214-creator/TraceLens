# Launch the Docker broker belonging to this checkout, independently of the API.
$ErrorActionPreference = 'Stop'
$state = Join-Path $PSScriptRoot 'data'
$queue = Join-Path $state 'repair-queue'
$heartbeat = Join-Path $queue 'worker.heartbeat'
$pidFile = Join-Path $state 'repair-worker.pid'
$worker = Join-Path $PSScriptRoot 'python\sandbox_worker.py'
$interpreter = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'

if ($env:TL_REPAIR_QUEUE -and [IO.Path]::GetFullPath($env:TL_REPAIR_QUEUE) -ne $queue) {
    throw 'Run this script with TL_REPAIR_QUEUE unset. It only manages the queue in this checkout.'
}
if (!(Test-Path -LiteralPath $interpreter -PathType Leaf)) {
    throw 'Create .venv in this checkout before starting the verification worker.'
}
New-Item -ItemType Directory -Path $state -Force | Out-Null

function Get-TraceLensBroker {
    if (!(Test-Path -LiteralPath $heartbeat -PathType Leaf)) { return }
    $owner = Get-Content -LiteralPath $heartbeat -First 1
    if ($owner -notmatch '^\d+$') { return }
    $process = Get-Process -Id ([int]$owner) -ErrorAction SilentlyContinue
    if (!$process -or $process.ProcessName -notin 'python','python3') { return }
    $info = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId=$owner"
    if (!$info.CommandLine -or !$info.CommandLine.Contains($worker)) { return }
    return $process
}

# The Windows venv redirector may start a child process. Track the PID reported
# by that interpreter, not the short-lived launcher PID.
$lockFile = Join-Path $state 'repair-start.lock'
$lock = [IO.File]::Open($lockFile, 'OpenOrCreate', 'ReadWrite', 'None')
try {
    $broker = Get-TraceLensBroker
    if (!$broker) {
        $params = '-IB "' + $worker + '"'
        $launcher = Start-Process -FilePath $interpreter -WindowStyle Hidden -ArgumentList $params -WorkingDirectory $PSScriptRoot -RedirectStandardOutput (Join-Path $state 'repair-worker.out') -RedirectStandardError (Join-Path $state 'repair-worker.err') -PassThru
        for ($i=0; $i -lt 80; $i++) {
            Start-Sleep -Milliseconds 200
            $broker = Get-TraceLensBroker
            if ($broker -or $launcher.HasExited) { break }
        }
    }
    if (!$broker) {
        throw 'Verification unavailable. Check Docker in TraceLensLab, the python:3.12-alpine image and data/repair-worker.err.'
    }
    "$($broker.Id) $($broker.StartTime.Ticks)" | Set-Content -Encoding ascii -LiteralPath $pidFile
    $age = [DateTime]::UtcNow - (Get-Item -LiteralPath $heartbeat).LastWriteTimeUtc
    if ([Math]::Abs($age.TotalSeconds) -ge 12) {
        throw 'The worker has a stale heartbeat. Check data/repair-worker.err and run repair-stop.ps1 before retrying.'
    }
    Write-Output "TraceLens Python verification worker ready (PID $($broker.Id))."
} finally {
    $lock.Dispose()
}
