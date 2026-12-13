$ErrorActionPreference = 'Stop'
$state = Join-Path $PSScriptRoot 'data'
$pidFile = Join-Path $state 'repair-worker.pid'
if (!(Test-Path -LiteralPath $pidFile)) { return }
$parts = (Get-Content -LiteralPath $pidFile -First 1).Split(' ')
$proc = Get-Process -Id ([int]$parts[0]) -ErrorAction SilentlyContinue
if ($proc -and $proc.StartTime.Ticks -eq [long]$parts[1] -and $proc.ProcessName -in 'python','python3') {
    $stop = Join-Path $state 'repair-worker.stop'
    [string]$proc.Id | Set-Content -LiteralPath $stop -Encoding ascii
    if (!$proc.WaitForExit(29000)) {
        throw 'Repair worker is still completing its sandbox. No other process was stopped.'
    }
    Write-Output 'TraceLens Docker worker stopped.'
}
Remove-Item -LiteralPath $pidFile -ErrorAction SilentlyContinue
