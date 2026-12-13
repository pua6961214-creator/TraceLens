$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
New-Item -ItemType Directory -Path ../tools -Force | Out-Null
function Get-VerifiedFile([string]$uri,[string]$path,[string]$sha){
    if(!(Test-Path -LiteralPath $path)){
        & curl.exe -fSL --retry 2 --output "$path.partial" $uri
        if($LASTEXITCODE -ne 0){throw 'Download failed'}
        if((Get-FileHash -LiteralPath "$path.partial").Hash -ne $sha){throw 'Checksum mismatch'}
        Move-Item -LiteralPath "$path.partial" -Destination $path
    }
    if((Get-FileHash -LiteralPath $path).Hash -ne $sha){throw "Unexpected contents in $path"}
}
Get-VerifiedFile 'https://github.com/ggml-org/llama.cpp/releases/download/b13171/llama-b13171-bin-win-cpu-x64.zip' '../tools/llama.zip' '5d91f747a77f5418ba825ec7f6b7a51c31fdbada720a51ad6ba3c3982525fbef'
Get-VerifiedFile 'https://huggingface.co/Qwen/Qwen2.5-Coder-1.5B-Instruct-GGUF/resolve/main/qwen2.5-coder-1.5b-instruct-q4_k_m.gguf' '../tools/qwen.gguf' 'cc324af070c2ecbfd324a30884d2f951a7ff756aba85cb811a6ec436933bb046'
Get-VerifiedFile 'https://modelscope.cn/models/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/master/qwen2.5-0.5b-instruct-q4_k_m.gguf' '../tools/review.gguf' '74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db'
Get-VerifiedFile 'https://modelscope.cn/models/unsloth/Ministral-3-3B-Instruct-2512-GGUF/resolve/master/Ministral-3-3B-Instruct-2512-Q4_K_M.gguf' '../tools/strong.gguf' 'fd46fc371ff0509bfa8657ac956b7de8534d7d9baaa4947975c0648c3aa397f4'
Get-VerifiedFile 'https://modelscope.cn/models/Qwen/Qwen3-Embedding-0.6B-GGUF/resolve/master/Qwen3-Embedding-0.6B-Q8_0.gguf' '../tools/embed.gguf' '06507c7b42688469c4e7298b0a1e16deff06caf291cf0a5b278c308249c3e439'
if(!(Test-Path '../tools/llama/llama-server.exe')){
    Expand-Archive -LiteralPath '../tools/llama.zip' -DestinationPath '../tools/llama'
}
Write-Output 'Local model files verified.'
