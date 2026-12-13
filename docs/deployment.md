# Run TraceLens locally

[Project overview](../README.md) · [简体中文](../README_ZH.md) · [Compose services](../compose.yaml)

Choose the smallest setup that exercises what you want to see. The workbench is in Simplified Chinese. All commands below start in the repository root.

| Setup | What you can try | Where to open it |
| --- | --- | --- |
| Standalone JAR | Rules, evidence, job history and event replay in SQLite | [Local workbench](http://127.0.0.1:8787/) |
| Two nodes without models | Shared MySQL jobs, Redis notifications and cross-node replay | [Node A](http://127.0.0.1:8791/) · [Node B](http://127.0.0.1:8792/) |
| Full local stack | Model collaboration, retrieval, follow-up questions and Docker verification | [Node A](http://127.0.0.1:8791/) · [Node B](http://127.0.0.1:8792/) |

**Use a trusted local machine.** The workbench has no multi-user access control. Keep its ports on loopback. Redact secrets from logs, diffs and test data before submission. Stored jobs and exports can include source code, prompts and responses.

## 1. Run a diagnosis without a model

Install JDK 21 and Maven 3.9.x. Check that `mvn -version` reports Java 21. The first build needs network access to Maven dependencies. After packaging, rules mode runs locally without model downloads, Python or Docker.

```sh
mvn -B clean package
java -jar target/tracelens.jar
```

Open [the workbench](http://127.0.0.1:8787/), select **新建诊断** (new diagnosis), choose **规则基线** (rules) and submit a built-in example with **开始诊断**. Inspect the cited log lines in the report. The [health endpoint](http://127.0.0.1:8787/api/health) should show `status=UP` and `storage=SQLite`. A fresh standalone installation normally has `redis=OFF` and disabled model features.

Use Ctrl+C to stop the foreground JAR. One instance owns the `data/` directory at a time. To run with a separate data directory and port, use `java -Dtracelens.data=data-demo -jar target/tracelens.jar --server.port=8788`.

Windows users can alternatively run `.\start.ps1 -RulesOnly` and `.\stop.ps1`. Without the switch, the Windows launcher also checks for local model files in the sibling `tools` directory. Stop native model servers before starting Compose. They share ports.

## 2. Prepare the two-node environment

The supplied launchers target Windows x64, PowerShell, a local drive visible to WSL 2 and a dedicated distribution named **TraceLensLab**. Use the same JDK and Maven as above. The full repair path also requires **Python 3.11** with the Windows `py` launcher. Check it with `py -3.11 --version`.

The reference environment used Alpine Linux 3.22.8 with Docker Engine 28.3.3 and Compose 2.36.2 inside that distribution. Both application nodes share one MySQL instance and one Redis instance on the same host. This setup demonstrates task handoff, with no cross-host redundancy.

Run `wsl.exe --list --verbose` first. If a suitable `TraceLensLab` already exists, skip the import and verify Docker below. The project uses the fixed Compose name `tracelens`. Running a second checkout on the same engine can reuse the original containers and database volume.

### Set up a fresh WSL distribution

With [WSL 2 installed](https://learn.microsoft.com/en-us/windows/wsl/install), use the [Microsoft distribution import procedure](https://learn.microsoft.com/en-us/windows/wsl/use-custom-distro). This example pins the [Alpine x86-64 root filesystem and its published checksum](https://dl-cdn.alpinelinux.org/alpine/v3.22/releases/x86_64/). Choose an unused local install directory outside the repository.

```powershell
$archive = Join-Path $env:TEMP 'alpine-minirootfs-3.22.8-x86_64.tar.gz'
$lab = Join-Path $env:LOCALAPPDATA 'WSL\TraceLensLab'
$url = 'https://dl-cdn.alpinelinux.org/alpine/v3.22/releases/x86_64/alpine-minirootfs-3.22.8-x86_64.tar.gz'
$digest = '2d7f46af9b7e86ad64ebeba3fe9b75b62dd5b259e708afb2ab21268f627696e5'
if (Test-Path -LiteralPath $lab) { throw 'Choose a new installation path' }
curl.exe -fSL $url -o $archive
if ($LASTEXITCODE -ne 0 -or (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $digest) {
    throw 'Download or checksum failed'
}
New-Item -ItemType Directory -Path $lab | Out-Null
wsl.exe --import TraceLensLab $lab $archive --version 2
if ($LASTEXITCODE -ne 0) { throw 'WSL import failed' }
wsl.exe -d TraceLensLab -u root --exec apk add --no-cache docker docker-cli-compose
```

Check the [Alpine Docker installation](https://wiki.alpinelinux.org/wiki/Docker) and the repository mount from PowerShell. The shell scripts need LF line endings. The launcher can start the Docker daemon inside this distribution when needed.

```powershell
wsl.exe -d TraceLensLab -u root --exec docker --version
wsl.exe -d TraceLensLab -u root --exec docker compose version
wsl.exe -d TraceLensLab -u root --exec ls cluster.sh compose.yaml
```

### Check the cluster before downloading weights

```powershell
.\build.ps1
.\cluster.ps1 start -RulesOnly -NoBrowser
.\cluster.ps1 status
Invoke-RestMethod http://127.0.0.1:8791/api/health
Invoke-RestMethod http://127.0.0.1:8792/api/health
.\cluster.ps1 verify
```

The first start pulls container images. Expect `app-a` and `app-b`, each with `storage=MySQL` and `redis=UP`. Submit a rules job on one node and refresh the other to see the same report. The verify command recompiles a **fixed fixture** in a temporary container and prints `PASS: fixture recompiled`. It does not test model-generated patches.

The launcher generates private credentials in `cluster.env`. Keep this file with its matching MySQL volume. Regenerating it does not rotate the database password. Never publish it, the volume, or raw Compose configuration output containing expanded passwords.

## 3. Enable local models and repair

Stop the test cluster before changing profiles. The [download script](../setup-model.ps1) fetches the Windows llama.cpp runtime and approximately 4.4 GB of weights. It checks SHA-256 hashes before use. Reserve additional disk space for images, dependencies and data, and enough WSL memory for all four model servers and the database. Review upstream model terms before use.

```powershell
.\cluster.ps1 stop
.\setup-model.ps1
.\cluster.ps1 start -NoBrowser
.\cluster.ps1 status
```

Weights live in **`../tools/`**, beside the repository. Startup chooses Compose profiles based on file presence. The full stack uses nine persistent containers plus a separate Windows verification worker.

| File or service | Purpose | Host port |
| --- | --- | --- |
| `qwen.gguf` | Qwen2.5-Coder 1.5B | 18788 |
| `review.gguf` | Qwen2.5 0.5B | 18789 |
| `embed.gguf` | Qwen3-Embedding 0.6B | 18790 |
| Python service | Model routing and collaboration | 18791 |
| `strong.gguf` | Ministral 3 3B | 18793 |

```powershell
foreach ($port in 8791, 8792) {
    Invoke-RestMethod "http://127.0.0.1:$port/api/health" |
        Select-Object node,storage,redis,qwen,duet,council,strong,pilot,embedding,repair
}
```

Check the individual feature flags on **both** nodes. For the full stack, all listed flags after `redis` should be true. In **新建诊断**, select **动态协作** for a model-backed diagnosis. To verify the worker, open **Java 修复** and run a single `Main.java` with an expected standard output. Check the last sandbox event to see whether the output matched.

The [worker](../python/sandbox_worker.py) runs one temporary container per check. It expects a standalone program with no input or external dependencies. Limits include 16,000 source characters, 2,000 expected-output characters, 8 seconds for compilation and 4 seconds for execution. Output comparison normalizes newlines and ignores trailing whitespace. Test additional inputs before adopting a proposed patch.

## Operations and troubleshooting

| Symptom | What to check |
| --- | --- |
| No model features | Check all four sibling files and host port conflicts. Stop the stack before switching profiles. |
| Repair unavailable | Check `py -3.11 --version`, `data/repair-worker.err` and the local `eclipse-temurin:21-jdk-alpine` image in TraceLensLab. The worker disables pulls. After fixing the issue, use `.\repair-stop.ps1` then `.\repair-start.ps1`. |
| WSL cannot see scripts | Run from the repository root on a WSL-mounted Windows drive. Check the distribution name, working directory, and LF line endings. |
| Slow start | Check `.\cluster.ps1 status` and available WSL memory. For a smaller demo, stop the stack and restart with `-RulesOnly`. |
| Changes missing after rebuilding | Stop local launchers and Compose first, run `.\build.ps1`, then start again. Containers mount the packaged JAR read-only. |

Use `.\cluster.ps1 stop` to stop all profiles and the verification worker while retaining the database. Next time, `.\cluster-start.cmd` launches the stack with available models and opens the browser.
