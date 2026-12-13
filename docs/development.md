# Developing TraceLens

[Project](../README.md) · [简体中文](../README_ZH.md) · [Evaluation](evaluation.md) · [CI](../.github/workflows/ci.yml)

## Run the workbench

Use Python 3.11 or 3.12 from the repository root. CI uses Python 3.12. Node.js 20+ is needed for the integration checks and MCP bridge. The default rules workflow runs locally with SQLite and no model weights.

Create a virtual environment with `python -m venv .venv`. Activate it with `.venv\Scripts\Activate.ps1` in PowerShell or `source .venv/bin/activate` in Bash. In PowerShell you can also use `.venv\Scripts\python.exe` in place of `python` below.

```sh
python -m pip install -r requirements.txt
python -m pytest -q
python python/app.py
```

Open [the workbench](http://127.0.0.1:8887/) and select a sample in rules mode. The [health response](http://127.0.0.1:8887/api/health) reports storage and model availability separately. Stop the foreground server with Ctrl+C.

Set `TL_PORT` before startup to change the loopback port. Use the same value in terminals running client scripts. For an isolated SQLite workspace, leave `TL_MYSQL_HOST` unset and point `TL_DATA` to a fresh directory. The default database is `data/tracelens-python.db`.

## Find the implementation

| Area | Entry points | What to verify |
| --- | --- | --- |
| API and UI | [FastAPI](../python/app.py), [web assets](../web/) | Refresh after editing static files. Restart the server after Python changes. Check submission, job history and SSE replay. |
| Diagnosis | [LangGraph workflow](../python/diagnosis.py), [LangChain tools](../python/evidence.py) | Preserve source line IDs through tool reads, guard corrections and final reports. |
| Persistence | [Store](../python/store.py), [tests](../python/test_store.py) | Each event and its next-step checkpoint commit together. Expired workers must lose write access. |
| Models and memory | [Adapters](../python/models.py), [routing](../python/pilot.py), [retrieval](../python/memory.py) | Check fallback after invalid model output and keyword search when embeddings are unavailable. |
| Repair | [Repair graph](../python/repair.py), [Docker worker](../python/sandbox_worker.py) | Verify the original script and each edited version in separate containers. |

Pytest discovers tests under `python/` and `tests/` with `python/` on the import path. Run a subset with `python -m pytest -q python/test_memory.py`. The real container test is opt-in.

## Exercise Docker isolation

The worker uses `--pull=never`. Start Docker and preload the image in the daemon the worker uses. On Linux, run the following from Bash.

```sh
docker pull python:3.12-alpine
TL_RUN_SANDBOX_TESTS=1 python -m pytest -q python/test_sandbox_worker.py -k RealContainerTests
```

On Windows, the worker invokes Docker in the `TraceLensLab` WSL distribution. From PowerShell, run the equivalent check there using the Windows Python process.

```powershell
wsl.exe -d TraceLensLab -u root --exec docker pull python:3.12-alpine
$env:TL_RUN_SANDBOX_TESTS = '1'
try {
    python -m pytest -q python/test_sandbox_worker.py -k RealContainerTests
} finally {
    Remove-Item Env:TL_RUN_SANDBOX_TESTS -ErrorAction SilentlyContinue
}
```

The [seven cases](../python/test_sandbox_worker.py) exercise UTF-8 output, unprivileged execution without the Docker socket, syntax errors, output mismatches, runtime errors, timeouts and output limits. They call the worker directly and require no running API or model.

## CI

[GitHub Actions](../.github/workflows/ci.yml) runs on pushes to `main` and `python-langgraph`, pull requests and manual dispatches. On Ubuntu it installs [requirements](../requirements.txt), runs pytest, starts the SQLite app, checks health, then runs `node integration.mjs` and `node evaluate.mjs rules`. Select **Actions → CI → Run workflow** and enable **Run Python samples in disposable Docker containers** to add the Linux Docker job. The Windows WSL path needs a local Windows run.
