# Developing TraceLens

[English overview](../README.md) · [中文介绍](../README_ZH.md) · [CI workflow](../.github/workflows/ci.yml)

Run all commands from the repository root. A JDK, Maven and Python are enough to change the UI, work on the rule-based diagnostic path and run the default regression suites. Maven needs network access on a fresh machine to resolve dependencies.

## Build and test

Use JDK 21, Maven 3.9 and Python 3.11. The Python regression suite uses the standard library. On Windows, `py -3.11` can replace `python`.

```sh
mvn -B -ntp -DfailIfNoTests=true verify
python -B -m unittest discover -s python -v
```

| Change | Start here | What to check |
| --- | --- | --- |
| Tool selection and evidence | [Java tests](../src/test/java/dev/tracelens/) | Cited lines exist, repeated reads are bounded and a resumed job preserves completed steps. |
| Model routing and prompts | [Python tests](../python/test_pilot.py) | Isolate the first round, preserve the latest question and handle invalid provider responses. |
| Retrieval | [Vector index tests](../src/test/java/dev/tracelens/VectorIndexTest.java) | A local HTTP stub exercises the embedding cache and keyword fallback. |
| Repair | [Planner tests](../src/test/java/dev/tracelens/PilotTest.java) and [worker tests](../python/test_sandbox_worker.py) | Distinguish a proposed edit from a verified result. Exercise the real container path separately. |
| Web workbench | [Static files](../src/main/resources/static/) | Rebuild the JAR after changing HTML, JavaScript or CSS. Review the desktop and mobile views. |

Maven writes test output to `target/surefire-reports/` and builds `target/tracelens.jar`. The default Python run reports one intentional skip for the real-container test. Neither suite needs a live language model.

## Try the packaged application

Start one loopback-only process using a disposable SQLite directory. Choose a free port if 8787 is in use.

```sh
java "-Dtracelens.data=target/dev-data" -jar target/tracelens.jar --server.port=8787
```

Open [the workbench](http://127.0.0.1:8787/) or use a second terminal to submit a [method-rename failure](../src/main/resources/cases/01.json). In Windows PowerShell, use `curl.exe` for these commands.

```sh
curl -fsS http://127.0.0.1:8787/api/health
curl -fsS -H "Content-Type: application/json" --data-binary "@src/main/resources/cases/01.json" "http://127.0.0.1:8787/api/jobs?mode=rules"
```

Use the returned `id` to open `http://127.0.0.1:8787/api/jobs/<id>`. The expected final state is `SUCCEEDED`, with `report.finding.label` equal to `compile`. Stop the terminal process with Ctrl+C. Cleaning `target/` removes this development database.

## Verify Docker isolation

The production [worker](../python/sandbox_worker.py) runs on Windows and invokes Docker inside the `TraceLensLab` WSL distribution. Start that Docker daemon first. The worker uses `--pull=never`, so preload the JDK image in the same daemon. The following commands run the real test suite from PowerShell.

```powershell
wsl.exe -d TraceLensLab -u root --exec docker pull eclipse-temurin:21-jdk-alpine
$env:TL_RUN_SANDBOX_TESTS = '1'
try {
    py -3.11 -B -m unittest discover -s python -p test_sandbox_worker.py -v
} finally {
    Remove-Item Env:TL_RUN_SANDBOX_TESTS -ErrorAction SilentlyContinue
}
```

The seven container scenarios cover UTF-8 output, absence of the Docker socket, compilation failure, output mismatch, an exception, a timeout and excessive output. The test supplies fixed Java programs. It does not require a model or a running Web application.

## GitHub Actions

The [CI workflow](../.github/workflows/ci.yml) runs on pushes to `main`, pull requests and manual dispatches. The Java job packages the application, loads its HTML, checks the health endpoint and submits the same rules fixture shown above. The Python job runs offline tests.

For the optional container job, select **Actions → CI → Run workflow** and enable **Run disposable Java containers on the Linux runner**. That job substitutes the Linux runner's native `docker` command for the Windows launch prefix in the test process only. It uses real containers with the worker's isolation settings and fails if the container test is skipped. Only a Windows test exercises the WSL bridge itself.

## Additional local checks

With both cluster nodes, models and the repair worker online, these checks submit real tasks. Use a local development instance. They write to `reports/`, leave job records in the database and may overwrite earlier reports.

```powershell
New-Item -ItemType Directory -Force reports | Out-Null
py -3.11 -B python/pilot_verify.py pass
py -3.11 -B python/pilot_verify.py retry
```

For the [browser checks](../pilot-check.cjs), install Chrome and Node.js 20 or newer, then run the following commands. The script checks both nodes, captures screenshots and creates a temporary knowledge note to test cross-language search.

```sh
npm install --no-save --package-lock=false playwright-core
node pilot-check.cjs 8791 8792
```

Review screenshots and output for sensitive data before sharing them. Keep local databases, credentials, source submissions and model files out of commits.
