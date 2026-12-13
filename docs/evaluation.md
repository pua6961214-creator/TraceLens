# What the tests demonstrate

[Project](../README.md) · [简体中文](../README_ZH.md) · [Reproduce the examples](../examples/README.md) · [Test commands](development.md)

There are three different questions here. Does the code pass its regression tests? Can a real execution recover from a particular failure? How accurately does it diagnose unseen builds? This repository has evidence for the first two. It does not contain an independent benchmark of the third.

## Repeatable checks

| Layer | Result on the Windows reference machine | How to repeat |
| --- | --- | --- |
| Java 21 | 27 tests passed, no skips | `mvn -B clean package` |
| Python 3.11 | 25 passed with real Docker checks enabled | Set `TL_RUN_SANDBOX_TESTS=1` and run `py -3.11 -B -m unittest discover -s python -v` |
| Packaged workbench | HTTP 200, SQLite ready. The [rename fixture](../src/main/resources/cases/01.json) returned `compile` with references `L2`, `L5` and `D2` | [Submit via HTTP](../examples/README.md) |

The default Python run skips the container integration test. The optional GitHub Actions Docker job uses a Linux host instead of the Windows WSL launcher. See the [workflow](../.github/workflows/ci.yml) for the exact steps.

## Recorded full-stack runs

These are individual runs on a Windows host with two Spring Boot instances, MySQL, Redis, a local Python router, Ministral and Qwen chat models, Qwen3 embeddings and a Docker verification worker. Model responses, latency and the number of rounds may vary.

### The first edit failed the output check

The input was [Main.java](../examples/repair/Main.java) with [expected output 5](../examples/repair/expected.txt). The worker used a fresh container for every check.

| Source | Compiler and stdout | Verification time in this run |
| --- | --- | ---: |
| Original | Cannot resolve `oldSum` | 1,235 ms |
| First edit | Compiles, prints `-1` | 1,125 ms |
| Second edit | Compiles, prints `5` | 1,203 ms |

[View the patch and all three checks](images/repair.png). These timings refer to the verification steps alone. A separate already-correct submission passed immediately with zero patches. The test covers a single output assertion. There is no repository-wide build or merge.

### What happens when the models disagree?

The analyst and reviewer examined the [parser example](../src/main/resources/cases/01.json). After requesting the diff, they still differed at round four. The planner stopped repeated reasoning, kept the disagreement visible and recorded the rule-checked classification. [View the plan](images/diagnosis.png).

The [dialogue test](../python/pilot_dialogue_verify.py) sent five follow-ups across alternating nodes. The fifth reply included an earlier-turn summary in its sources. This checks history continuity and context selection. It cannot guarantee that every generated statement is correct.

### Retrieval, fallback and recovery

| Experiment | Observation | Reproduction path |
| --- | --- | --- |
| Cross-language retrieval | The query `connection pool timeout` ranked the temporary Chinese note “数据库连接池耗尽” first, with cosine similarity 0.6581. | [Browser check](../pilot-check.cjs) |
| Model fallback | With the primary route unavailable in an isolated test process, a Qwen route responded. | [Routing implementation](../python/pilot.py) and [tests](../python/test_pilot.py) |
| Duplicate submission | 20 concurrent deliveries with the same key to the two local nodes produced one job ID. | [Cluster exercise](../cluster-test.mjs) |
| Worker interruption | After one worker was paused, the other took over from the saved checkpoint. The job completed on attempt two. | [Cluster exercise](../cluster-test.mjs) |

Run fault-injection scripts only in a dedicated development cluster. They interrupt containers. The two nodes share a single host, database and Redis service. This experiment measures local recovery, with no claim about cross-host availability.

## Interpreting the results

The [built-in cases](../src/main/resources/cases/) are development fixtures. Some were used to tune the deterministic checks. Count model proposals, guard corrections and final verdicts separately when evaluating new data. A system verdict can be correct even if an agent's initial explanation was wrong.

Screenshots show synthetic examples with the history list masked. Fresh runs produce local records under `data/` or in MySQL. Raw logs, conversation exports, credentials and downloaded weights are excluded from the repository.
