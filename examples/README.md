# Diagnose and repair two Python failures

[English](../README.md) · [简体中文](../README_ZH.md) · [Deployment](../docs/deployment.md)

Run these commands from the repository root. Both workflows use the [local workbench](http://127.0.0.1:8887/). The first runs with a Python environment alone. The second also needs a local model and Docker.

## 1. Trace a NameError to a renamed function

Start the FastAPI server. On Windows, run `.\start.ps1` in PowerShell. On Linux, activate the project environment, install `requirements.txt` and run `python python/app.py`.

Open **新建诊断**, choose **规则基线** and select **Python · 函数改名后仍调用旧名称**. The [sample](../cases/00.json) includes a traceback and a diff. The application reads them as text. It does not execute the application that produced the traceback.

The report links `L4`, the undefined name `normalize`, to `D2`, the deleted function declaration. Open **比对代码变更** in the timeline to see that the new function is called `clean`. The caller still needs updating. The API groups these source errors under the compatibility label `compile`.

![Python diagnosis with log and diff evidence](../docs/images/diagnosis.png)

To submit the same fixture through the API, use another PowerShell window. The idempotency key lets you submit the same request again and retrieve the existing job.

```powershell
$base = 'http://127.0.0.1:8887/api'
$job = Invoke-RestMethod -Method Post -Uri "$base/jobs?mode=rules" -ContentType 'application/json' -Headers @{'Idempotency-Key'='python-rename-v1'} -InFile 'cases/00.json'
do {
    Start-Sleep -Milliseconds 500
    $job = Invoke-RestMethod "$base/jobs/$($job.id)"
} while ($job.status -in 'QUEUED','RUNNING')
$job.report.finding
$job.report.evidence
Invoke-RestMethod "$base/jobs/$($job.id)/history"
```

In a POSIX terminal, use curl to create the job and open the returned ID at `http://127.0.0.1:8887/#<id>`.

```sh
curl -fsS -H 'Content-Type: application/json' -H 'Idempotency-Key: python-rename-v1' \
  --data-binary @cases/00.json 'http://127.0.0.1:8887/api/jobs?mode=rules'
```

To compare with model-assisted diagnosis, start the [model services](../docs/deployment.md), use `mode=pilot` and choose a fresh key. Compare the analyst and reviewer citations, the additional evidence they requested and their stopping reason.

## 2. Repair a Python script in isolated containers

Start a supported model endpoint and ensure Docker has the `python:3.12-alpine` image. On Windows the worker uses Docker in the `TraceLensLab` WSL distribution. On Linux it uses the local Docker CLI. Start the worker from the same checkout as the API.

| Platform | Start worker | Stop worker |
| --- | --- | --- |
| Windows PowerShell | `.\repair-start.ps1` | `.\repair-stop.ps1` |
| Linux with the virtual environment active | `python python/sandbox_worker.py` | Press Ctrl+C in the worker terminal |

Refresh the workbench and confirm that `/api/health` reports `repair: true`. Select **修复验证** and keep **混合故障 · 函数名与计算错误**. This loads [main.py](repair/main.py) and the [expected output](repair/expected.txt). Click **运行并验证**. Expand each Docker result to compare versions.

| Version | Source change | Observed result |
| --- | --- | --- |
| Original | Calls `old_sum(2, 3)` when only `sum_values` is defined | `runtime_error` with a NameError |
| First patch | Calls `sum_values(2, 3)` | `mismatch` because subtraction prints `-1` |
| Second patch | Returns `a + b` | `passed` with output `5` |

![Python repair with separate Docker checks](../docs/images/repair.png)

The exact edits can vary by model. A job with status `SUCCEEDED` can still be `unresolved`. Check for a final `passed` result and the `fixed` label, then inspect the downloaded `main.py`. Repeat with `print(sum_values(0, -3))` and expected output `-3` to catch a fix specific to the original example.

For API clients, use `POST /api/jobs?mode=repair`. Send the script as `log`, an empty string as `diff` and the expected standard output as `tests`. The worker checks each version in a fresh container with no network, no host mount and a read-only root filesystem. Use a self-contained script with no interactive input.

## Optional browser checks

The following scripts use Node.js 20+, a local Chrome installation and Playwright Core. They only connect to loopback addresses. No browser dependencies are required by FastAPI.

```sh
npm install --no-save --package-lock=false playwright-core
node pilot-check.cjs --smoke
```

The smoke check runs a rules job, opens the saved report in a fresh browser context, checks the narrow-screen layout and inspects the repair form when available. It calls no inference endpoint. Screenshots stay under the ignored `data/` directory.

For model-backed checks, use a disposable test database. These checks create job records. The pilot and council checks also add temporary knowledge notes and remove them after the test. Their local reports stay under `reports/`.

| Command | Checks | Additional requirements |
| --- | --- | --- |
| `node pilot-check.cjs` | Dynamic diagnosis, Python repair, download, hybrid search | Model, Docker worker and embedding service |
| `node council-check.cjs` | Two rounds, pause/resume, note retrieval and two chat turns | Primary and reviewer models |
| `node duet-check.cjs` | Analyst, reviewer, pause/resume and replay | Primary model |

All commands default to one node on port 8887. Append two local ports, for example `node pilot-check.cjs --smoke 8891 8892`, to submit on one node and replay on another node with shared storage.
