# Request a graceful stop by PID. Never kill a process based on its name.
$ErrorActionPreference = 'Stop'
$state = Join-Path $PSScriptRoot 'data'
$pidFile = Join-Path $state 'repair-worker.pid'
$heartbeat = Join-Path $state 'repair-queue\worker.heartbeat'
$worker = Join-Path $PSScriptRoot 'python\sandbox_worker.py'
if (!(Test-Path -LiteralPath $pidFile -PathType Leaf)) { return }
$lockFile = Join-Path $state 'repair-start.lock'
$lock = [IO.File]::Open($lockFile, 'OpenOrCreate', 'ReadWrite', 'None')
try {
    $entry = Get-Content -LiteralPath $pidFile -First 1
    if ($entry -notmatch '^(\d+) (\d+)$') { throw 'Invalid worker PID file.' }
    $owner = [int]$Matches[1]
    $started = [long]$Matches[2]
    $broker = Get-Process -Id $owner -ErrorAction SilentlyContinue
    if ($broker -and $broker.StartTime.Ticks -eq $started) {
        $info = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId=$owner"
        if (!$info.CommandLine -or !$info.CommandLine.Contains($worker) -or
            (Get-Content -LiteralPath $heartbeat -First 1) -ne [string]$owner) {
            throw 'Worker identity mismatch. No process was stopped.'
        }
        $stopFile = Join-Path $state 'repair-worker.stop'
        [string]$owner | Set-Content -LiteralPath $stopFile -Encoding ascii
        if (!$broker.WaitForExit(29000)) { throw 'The verification worker is still finishing a sandbox run.' }
        Write-Output 'TraceLens Python verification worker stopped.'
    }
    Remove-Item -LiteralPath $pidFile
} finally {
    $lock.Dispose()
}
