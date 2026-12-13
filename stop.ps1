$ErrorActionPreference='Stop'
$data=Join-Path $PSScriptRoot 'data'
$path=Join-Path $data 'python-api.json'
if (!(Test-Path -LiteralPath $path)){Write-Output 'No managed server.'; return}
$record=Get-Content -LiteralPath $path -Raw | ConvertFrom-Json
if($record.token -notmatch '^[a-f0-9]{32}$'){throw 'Invalid server record.'}
$flag=Join-Path $data ('stop-'+$record.token)
[IO.File]::WriteAllText($flag,'stop')
for($n=0;$n -lt 45;$n++){
    if (!(Test-Path -LiteralPath $path)){Write-Output 'TraceLens stopped.';return}
    Start-Sleep -Milliseconds 400
}
throw 'Shutdown not confirmed. Inspect data/api.err.log.'
