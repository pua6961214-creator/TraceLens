param([ValidateSet('start','stop','status','verify')][string]$Action='status',[switch]$RulesOnly,[switch]$NoBrowser)
$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
if($Action -eq 'start'){
    New-Item -ItemType Directory -Path 'data/repair-queue' -Force | Out-Null
    if(!(Test-Path target/tracelens.jar)){& .\build.ps1}
    if(!(Test-Path -LiteralPath 'cluster.env')){
        $keys=foreach($name in @('ROOT_PASS','DB_PASS','REDIS_PASS')){
            $bytes=New-Object byte[] 24
            $rng=[Security.Cryptography.RandomNumberGenerator]::Create()
            $rng.GetBytes($bytes)
            $rng.Dispose()
            $name+'='+[BitConverter]::ToString($bytes).Replace('-','').ToLowerInvariant()
        }
        $keys | Set-Content -LiteralPath 'cluster.env' -Encoding ascii
    }
}
if($RulesOnly){$mode='rules'}else{$mode='ai'}
& wsl.exe -d TraceLensLab -u root --exec sh cluster.sh $Action $mode
if($LASTEXITCODE -ne 0){throw 'Check WSL TraceLensLab and Docker Compose. See docs/deployment.md.'}
if($Action -eq 'stop'){& .\repair-stop.ps1}
if($Action -eq 'start'){
    if(!$RulesOnly){
        try { & .\repair-start.ps1 } catch { Write-Warning 'Docker verification worker unavailable. Other modes still work.' }
    }
    $wantAI=(!$RulesOnly -and (Test-Path '../tools/qwen.gguf'))
    $wantCouncil=($wantAI -and (Test-Path '../tools/review.gguf'))
    $wantPilot=($wantCouncil -and (Test-Path '../tools/strong.gguf') -and (Test-Path '../tools/embed.gguf'))
    foreach($port in @(8791,8792)){
        $address="http://127.0.0.1:$port"
        $ready=$false
        for($i=0;$i -lt 75;$i++){
            try{
                $result=Invoke-RestMethod -Uri "$address/api/health" -TimeoutSec 4
                if($result.storage -eq 'MySQL' -and $result.redis -eq 'UP' -and $result.duet -and (!$wantAI -or $result.qwen) -and (!$wantCouncil -or $result.council) -and (!$wantPilot -or ($result.strong -and $result.embedding))){
                    Write-Output "$address/  $($result.node) MySQL Redis UP"
                    $ready=$true
                    break
                }
            }catch{}
            Start-Sleep -Seconds 1
        }
        if(!$ready){throw "Readiness timeout for $address. Run cluster.ps1 status."}
    }
    if(!$NoBrowser){Start-Process -FilePath 'http://127.0.0.1:8791/'}
}
