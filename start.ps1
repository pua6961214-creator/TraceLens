param([switch]$RulesOnly,[switch]$NoBrowser)
$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
New-Item -ItemType Directory -Path data -Force | Out-Null
function Test-LocalService([string]$url) {
    try { return (Invoke-WebRequest -UseBasicParsing -Uri $url -TimeoutSec 2).StatusCode -eq 200 } catch {return $false}
}
function Start-LocalService($exe,$cwd,$params,$name,$address) {
    if (Test-LocalService $address) {return}
    $stamp=Get-Date -Format 'yyyyMMdd-HHmmss'
    $process=Start-Process -FilePath $exe -WindowStyle Hidden -WorkingDirectory $cwd -ArgumentList $params -RedirectStandardOutput "$PSScriptRoot\data\$name-$stamp.out" -RedirectStandardError "$PSScriptRoot\data\$name-$stamp.err" -PassThru
    "$($process.Id) $($process.StartTime.Ticks)" | Set-Content "data/$name.pid"
    for($i=0;$i -lt 40;$i++){
        Start-Sleep -Milliseconds 550
        if ($process.HasExited){break}
        if(Test-LocalService $address){return}
    }
    throw "Startup failed. See data/$name-$stamp.out and .err"
}
$java="C:\Program Files\Java\jdk-21\bin\java.exe"
if (!(Test-Path $java)) {$java=(Get-Command java.exe).Source}
if (!(Test-Path 'target/tracelens.jar')) {& .\build.ps1}
if (!$RulesOnly -and (Test-Path '../tools/llama/llama-server.exe') -and (Test-Path '../tools/qwen.gguf')) {
    $tools=(Resolve-Path '../tools').Path
    Start-LocalService "$tools\llama\llama-server.exe" $tools '-m qwen.gguf --host 127.0.0.1 --port 18788 -c 4096 -t 4 -np 1 --alias tracelens-qwen --no-webui' 'qwen' 'http://127.0.0.1:18788/health'
}
if (!$RulesOnly -and (Test-Path '../tools/llama/llama-server.exe') -and (Test-Path '../tools/review.gguf')) {
    $tools=(Resolve-Path '../tools').Path
    Start-LocalService "$tools\llama\llama-server.exe" $tools '-m review.gguf --host 127.0.0.1 --port 18789 -c 4096 -t 2 -np 1 --alias tracelens-review --no-webui' 'review' 'http://127.0.0.1:18789/health'
}
if (!$RulesOnly -and (Test-Path '../tools/llama/llama-server.exe')) {
    $tools=(Resolve-Path '../tools').Path
    if (Test-Path '../tools/strong.gguf') {
        try { Start-LocalService "$tools\llama\llama-server.exe" $tools '-m strong.gguf --host 127.0.0.1 --port 18793 -c 6144 -t 4 -np 1 --alias tracelens-strong --no-webui' 'strong' 'http://127.0.0.1:18793/health' }
        catch { Write-Warning 'Strong backend unavailable, using Qwen.' }
    }
    if (Test-Path '../tools/embed.gguf') {
        try { Start-LocalService "$tools\llama\llama-server.exe" $tools '-m embed.gguf --host 127.0.0.1 --port 18790 --embedding --pooling last -c 2048 -b 1024 -ub 1024 -t 2 -np 1 --alias tracelens-embed --no-webui' 'embed' 'http://127.0.0.1:18790/health' }
        catch { Write-Warning 'Embedding backend unavailable, using keyword search.' }
    }
}
if (!$RulesOnly -and !(Test-LocalService 'http://127.0.0.1:18791/health') -and (Get-Command py.exe -ErrorAction SilentlyContinue)) {
    try {
        $pythonExe = & py.exe -3 -c "import sys; print(sys.executable)"
        if($pythonExe -and (Test-Path -LiteralPath $pythonExe)){
            Start-LocalService $pythonExe $PSScriptRoot '-IB python/duet.py' 'duet' 'http://127.0.0.1:18791/health'
        }
    }catch{Write-Warning 'Optional Python service unavailable. Other modes still work.'}
}
Start-LocalService $java $PSScriptRoot '-Xmx512m -Dfile.encoding=UTF-8 -jar target/tracelens.jar' 'server' 'http://127.0.0.1:8787/api/health'
Write-Output 'TraceLens: http://127.0.0.1:8787/'
if(!$NoBrowser){Start-Process -FilePath 'http://127.0.0.1:8787/'}
