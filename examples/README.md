# Two failures to reproduce

[English](../README.md) · [简体中文](../README_ZH.md) · [Deployment](../docs/deployment.md)

Run the commands from the project root. Diagnosis and repair have separate inputs. The first example needs only the JAR. The second needs a running model service and the Docker verification worker.

## 1. A rename broke the build

The [compiler log and diff](../src/main/resources/cases/01.json) show the declaration changing from `normalize` to `clean`. The call site still uses the old name.

With the standalone server running, submit a job in a second terminal. This PowerShell example uses a fixed idempotency key so repeating the identical request returns the same job.

```powershell
$base = 'http://127.0.0.1:8787/api'
$job = Invoke-RestMethod -Method Post -Uri "$base/jobs?mode=rules" -ContentType 'application/json' -Headers @{'Idempotency-Key'='rename-example-v1'} -InFile 'src/main/resources/cases/01.json'
do {
    Start-Sleep -Milliseconds 500
    $job = Invoke-RestMethod "$base/jobs/$($job.id)"
} while ($job.status -in 'QUEUED','RUNNING')
$job.report.finding
Invoke-RestMethod "$base/jobs/$($job.id)/history"
```

For a POSIX terminal, submit the same fixture with curl and open the job in the UI.

```sh
curl -fsS -H 'Content-Type: application/json' -H 'Idempotency-Key: rename-example-v1' \
  --data-binary @src/main/resources/cases/01.json 'http://127.0.0.1:8787/api/jobs?mode=rules'
```

Look for `compile` and references to the missing symbol. To compare the agent path, repeat with `mode=pilot` on the full stack at port 8791 and a fresh key. Expand the role cards to see when the reviewers request a diff and whether they agree.

![A diagnosis run reading the diff after the first vote](../docs/images/diagnosis.png)

## 2. The compiler accepted the first fix. The output check rejected it.

1. Open **修复验证** in the [full local workbench](http://127.0.0.1:8791/).
2. Paste [Main.java](repair/Main.java) into the source field and enter [5](repair/expected.txt) as the expected output. This sample deliberately contains two bugs.
3. Submit the job and inspect the compiler output, each proposed edit and the last Docker result. Expand the final source before copying it.

| Observed stage | Change | Result |
| --- | --- | --- |
| Original | Calls `oldSum(2, 3)` | `compile_error` because only `sum` exists |
| Edit 1 | Call `sum(2, 3)` | `mismatch` because subtraction prints `-1` |
| Edit 2 | Compute `a + b` | `passed` with output `5` |

![Two edits checked in three fresh containers](../docs/images/repair.png)

Model proposals can vary. A successful job indicates that the workflow completed. For repairs, inspect the final sandbox result and the `fixed` or `unresolved` label. An additional input such as `sum(0, -3)` helps catch a patch that only works for this example.

The [verification script](../python/pilot_verify.py) submits the same source on node A and reads its results from node B. Run it with `py -3.11 -B python/pilot_verify.py retry` on Windows after creating a local `reports` folder. See [development](../docs/development.md) for the other checks.
