Set-Location -LiteralPath $PSScriptRoot
foreach ($name in @('server','qwen','review','duet','strong','embed')){
    $file="data/$name.pid"
    if(Test-Path $file){
        $parts=(Get-Content $file -First 1).Split(' ')
        $p=Get-Process -Id ([int]$parts[0]) -ErrorAction SilentlyContinue
        if($p -and $p.StartTime.Ticks -eq [long]$parts[1] -and $p.ProcessName -in 'java','llama-server','python','python3'){
            Stop-Process -Id $p.Id
            $p.WaitForExit(8000) | Out-Null
        }
    }
}
