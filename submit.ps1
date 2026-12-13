param(
    [Parameter(Mandatory=$true)][string]$LogPath,
    [string]$DiffPath,
    [string]$TestsPath,
    [string]$Title='Local CI',
    [string]$Delivery=[guid]::NewGuid().ToString(),
    [ValidateSet('rules','qwen','agent','ollama','duet','council','pilot')][string]$Mode='rules'
)
$ErrorActionPreference='Stop'
function Read-BuildArtifact([string]$path) {
    if([string]::IsNullOrWhiteSpace($path)){return ''}
    return [IO.File]::ReadAllText((Resolve-Path -LiteralPath $path).Path)
}
$data=[ordered]@{title=$Title;log=Read-BuildArtifact $LogPath;diff=Read-BuildArtifact $DiffPath;tests=Read-BuildArtifact $TestsPath}
$body=[Text.Encoding]::UTF8.GetBytes(($data | ConvertTo-Json -Compress))
$port=if ($env:TL_PORT) { [int]$env:TL_PORT } else { 8887 }
$url="http://127.0.0.1:$port/api/jobs"
$job=Invoke-RestMethod -Method Post -Uri ($url+'?mode='+$Mode) -ContentType 'application/json; charset=utf-8' -Headers @{'Idempotency-Key'=$Delivery} -Body $body
Write-Output ("http://127.0.0.1:$port/#"+$job.id)
