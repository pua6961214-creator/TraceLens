param([switch]$WithRepair)
$ErrorActionPreference='Stop'
$root=$PSScriptRoot
$python=Join-Path $root '.venv\Scripts\python.exe'
$data=Join-Path $root 'data'
$null=New-Item -ItemType Directory -Force -Path $data
if (!(Test-Path -LiteralPath $python)) {
    py -3.12 -m venv (Join-Path $root '.venv')
    if ($LASTEXITCODE -ne 0) {throw 'Install Python 3.12 first.'}
    & $python -m pip install -r (Join-Path $root 'requirements.txt')
    if ($LASTEXITCODE -ne 0) {throw 'Dependency installation failed.'}
}
if ($WithRepair) { & (Join-Path $root 'repair-start.ps1') }
$port=if ($env:TL_PORT) { [int]$env:TL_PORT } else { 8887 }
$url="http://127.0.0.1:$port"
$state=Join-Path $data 'python-api.json'
function Test-TraceLensApi {
    try {
        $status=Invoke-RestMethod "$url/api/health" -TimeoutSec 5
        return $status.runtime -eq 'LangChain + LangGraph'
    } catch {return $false}
}
if (Test-Path -LiteralPath $state) {
    $record=Get-Content -Raw -LiteralPath $state | ConvertFrom-Json
    if ((Get-Process -Id $record.pid -ErrorAction SilentlyContinue) -and $record.port -eq $port -and (Test-TraceLensApi)) {
        Write-Output "TraceLens ready at $url"
        return
    }
}
if (Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue) {throw "Port $port is already in use."}
$script=Join-Path $root 'python\local_server.py'
$process=Start-Process -FilePath $python -ArgumentList ('-B -X utf8 "' + $script + '"') -WindowStyle Hidden -WorkingDirectory $root -RedirectStandardError (Join-Path $data 'api.err.log') -RedirectStandardOutput (Join-Path $data 'api.out.log') -PassThru
for($n=0;$n -lt 35;$n++){
    Start-Sleep -Milliseconds 450
    if ($process.HasExited) {break}
    if (Test-TraceLensApi) {Write-Output "TraceLens ready at $url"; return}
}
throw 'Startup failed. Check data/api.err.log.'
