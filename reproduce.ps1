param([ValidateSet('rules','ollama','qwen','agent')][string]$Mode='qwen')
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$PSNativeCommandUseErrorActionPreference = $false
New-Item -ItemType Directory -Force -Path out,reports | Out-Null
$log = & javac '-J-Duser.language=en' '-J-Duser.country=US' -d out repro/Parser.java 2>&1 | Out-String
if ($LASTEXITCODE -eq 0 -or $log -notmatch 'cannot find symbol') { throw 'Expected a missing symbol. Please verify the fixture.' }
$diff = & git diff --no-index -- repro/Parser.before repro/Parser.java | Out-String
if ($LASTEXITCODE -ne 1) { throw 'Expected a Git diff.' }
$sample = [ordered]@{title='Parser / javac';log=$log;diff=$diff;tests=''}
$path=Join-Path $PSScriptRoot 'reports/javac-input.json'
[IO.File]::WriteAllText($path, ($sample | ConvertTo-Json), [Text.UTF8Encoding]::new($false))
$url='http://127.0.0.1:8787/api/jobs'
$job=Invoke-RestMethod -Method Post -Uri ($url+'?mode='+$Mode) -ContentType 'application/json; charset=utf-8' -InFile $path
for($i=0;$i -lt 180;$i++){
    Start-Sleep -Milliseconds 750
    $result=Invoke-RestMethod -Uri "$url/$($job.id)"
    if ($result.status -notin 'QUEUED','RUNNING') {break}
}
if($result.status -ne 'SUCCEEDED' -or $result.report.finding.label -ne 'compile'){throw "Diagnosis failed. $($result.error)"}
$result | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath reports/javac-result.json -Encoding utf8
$result.report | ConvertTo-Json -Depth 8
$fixed=Join-Path $PSScriptRoot 'out/Parser.java'
$source=Get-Content -LiteralPath 'repro/Parser.java' -Raw
[IO.File]::WriteAllText($fixed,$source.Replace('return normalize(title);','return clean(title);'),[Text.UTF8Encoding]::new($false))
& javac -d out $fixed
if ($LASTEXITCODE -ne 0) { throw 'Compilation after fixture fix failed.' }
Write-Output 'PASS  fixed fixture compiled in out/'
