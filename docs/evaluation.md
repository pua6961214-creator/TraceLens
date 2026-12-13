# Evaluating TraceLens

[Project](../README.md) · [简体中文](../README_ZH.md) · [Setup and CI](development.md)

Start the [local workbench](development.md#run-the-workbench) and open a second terminal in the repository root. Use the same virtual environment and port in both terminals. The scripts default to `127.0.0.1:8887`. They create jobs, and repeated runs can overwrite reports under `reports/`. Use a development database and review reports for sensitive material before sharing.

## Reproduce the rules checks

```sh
node integration.mjs
node evaluate.mjs rules
python python/compare.py --out py-rules
python python/scorecard.py py-rules
```

| Check | Observed on a local Windows run with SQLite |
| --- | --- |
| [HTTP, SSE and MCP](../integration.mjs) | Twenty concurrent submissions with the same key returned one job ID. A changed payload returned HTTP 409. After the first event, the client resumed and received the remaining five events in order. All three MCP tools passed and the bridge rejected repair submissions. |
| [Labelled cases](../evaluate.mjs) | All 12 jobs completed. All 12 labels matched and each report included every [required citation](../cases/labels.json). |
| [Python examples](../python/compare.py) | All eight jobs completed and matched their labels, including two cases where `unknown` was expected. |

These results describe regression fixtures used during development. Estimating accuracy on unseen builds requires a separate held-out set.

## Local migration checks

On Windows with Python 3.12, the Docker opt-in suite passed 58 tests and 23 subtests. The optional browser check with two nodes recorded a three-round investigation with a label conflict. The final rule check linked L4 to D2. The repair example ran three versions, moving from a runtime error to an output mismatch to a passing result of 5. The browser also downloaded the corrected file and found the temporary Chinese note about database connection pool exhaustion using an English query. These are observations from individual runs with local model endpoints. Timing, proposed patches and model votes can vary.

The fault drill used a dedicated MySQL and Redis pair. After the first worker lost its lease, the second attempt finished the graph with just one logged read. A stale write was rejected. A job completed while Redis was offline, and the Redis status recovered after restart.

## Read the reports

- `reports/evaluation-rules.json` records each verdict, required citation coverage, event names and elapsed time. The evaluator exits unsuccessfully if a case fails, has the wrong label or misses a required citation. For [case 01](../cases/01.json), expect `compile` with log lines `L2`, `L5` and diff line `D2`.
- `reports/py-rules.json` includes the input cases and full event history. The comparison script runs six fixed Python examples in a temporary directory and adds two inconclusive logs. It accepts no user-supplied programs. It checks final labels and reports incomplete jobs separately.
- `reports/py-rules.md` is the [scorecard](../python/scorecard.py). Mean duration covers successful jobs, including queue time and client polling. A timeout means polling ended while the server could still be working. Use `--timeout` on the comparison script to change the default 720-second limit per job.

## Compare models

With the local model endpoints configured, check [health](http://127.0.0.1:8887/api/health) for `qwen` and `pilot`, then run the same fixtures through each mode.

```sh
python python/compare.py --modes rules agent pilot --out comparison
python python/scorecard.py comparison
```

Inspect `plan` or `opinion` events for model proposals, `route` for the selected backend, and `guard` for additional evidence requests or corrections. A correct final label can follow an incorrect proposal. Compare the two separately and record model availability when interpreting differences.

## Optional end-to-end checks

| Command | Prerequisites and scope |
| --- | --- |
| `python python/pilot_dialogue_verify.py` | Use a model-enabled test workspace with only built-in notes. Checks five follow-ups, stored history and the earlier-turn summary. Add `--peer-port` with a second port to alternate between nodes sharing the database. |
| `python python/pilot_dialogue_verify.py --fallback-only` | Requires a working backup model. Simulates an unavailable primary endpoint within the test process. |
| `python python/pilot_verify.py retry` | Run the [Docker worker](development.md#exercise-docker-isolation) with `python python/sandbox_worker.py` in another terminal and enable a local model. The fixture expects a runtime error, an output mismatch and a passing revision. Use `pass` to check that correct code receives no edit. A pass covers one output assertion. |
| `python tests/cluster_check.py --web` | Requires both [cluster nodes](../cluster.py) running. Checks cross-node deduplication, shared history and event replay. |

For fault testing, use a dedicated development cluster with both Python nodes stopped and no active jobs. `python tests/cluster_check.py --inject` exercises lease expiry and checkpoint recovery, then **stops and restarts the cluster's Redis container** to verify that MySQL can still deliver jobs.
