<div align="center">

# TraceLens

**Trace a failed Java build back to the evidence. Check a proposed fix in a fresh container.**

[![CI](https://github.com/pua6961214-creator/TraceLens/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/pua6961214-creator/TraceLens/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-078573)](LICENSE)
![Java 21](https://img.shields.io/badge/Java-21-173047)
![Python 3.11](https://img.shields.io/badge/Python-3.11-173047)

**English** · [简体中文](README_ZH.md) · [Examples](examples/README.md) · [Architecture](docs/architecture.md) · [Deployment](docs/deployment.md) · [Evaluation](docs/evaluation.md)

</div>

TraceLens is a local web workbench for investigating CI failures. Give it a build log, a Git diff and an optional test report. It shows which lines the agents used, where they disagreed and why the investigation stopped. A separate repair workflow can test edits to a single `Main.java` against expected output.

## A fix that compiled and still failed

A call to `oldSum(2, 3)` broke the build. The first edit called the right method, but it printed **−1**. A second edit replaced subtraction with addition. Three isolated checks later, the program printed **5**. [Try the same example →](examples/README.md)

[![TraceLens showing the original failure, rejected output and verified change to the sum method](docs/images/repair.png)](examples/README.md)

## Quick start

**JDK 21 and Maven 3.9** are enough for a first diagnosis. Maven downloads dependencies on the first build. Rules mode runs without model weights, a hosted API key or Docker.

```sh
git clone https://github.com/pua6961214-creator/TraceLens.git
cd TraceLens
mvn -B clean package
java -jar target/tracelens.jar
```

1. Open [127.0.0.1:8787](http://127.0.0.1:8787/). The web interface is in Simplified Chinese.
2. Click **新建诊断** (new diagnosis), choose **规则基线** (rules), select the parser rename example and click **开始诊断** (start).
3. Compare `L2` and `L5` in the compiler log with `D2` in the diff. The method declaration changed, but one caller kept the old name.

For two agents, retrieval and Java repair, follow the [full setup guide](docs/deployment.md). The supplied launchers target Windows x64, Python 3.11, WSL 2 and Docker. Model weights download separately.

## How the agents investigate

| Step | What happens | Where to look |
| --- | --- | --- |
| Collect evidence | AgentScope exposes read-only tools for the supplied log, patch and test report. Each tool preserves line references. | [Agent.java](src/main/java/dev/tracelens/Agent.java) |
| Compare findings | An analyst and a reviewer vote independently, request missing evidence and record unresolved questions on a shared board. The planner stops on agreement, stagnation or a four-round limit. | [PilotPlanner.java](src/main/java/dev/tracelens/PilotPlanner.java) |
| Select a model | The Python router tries local Ministral and Qwen endpoints, reports fallback and limits the context sent on each turn. | [pilot.py](python/pilot.py) |
| Retrieve notes | Search combines words and 1,024-dimensional Qwen embeddings. Title and error signals rerank matches. Keyword search works without the embedding service. | [VectorIndex.java](src/main/java/dev/tracelens/VectorIndex.java) |
| Review the result | The UI streams events over SSE. The report retains cited lines and flags rule corrections. Follow-up questions use recent turns and older summaries. | [Web UI](src/main/resources/static/) |

<details>
<summary>View a diagnosis that stopped with an unresolved disagreement</summary>

![The planner requests a Git diff and stops when two consecutive rounds add no evidence](docs/images/diagnosis.png)

The two roles did not reach consensus. The evidence check identified a compile failure. The trace keeps the differing votes alongside the final finding.

</details>

## Pick a runtime

| Runtime | Storage and services | Use it for |
| --- | --- | --- |
| [Standalone](docs/deployment.md) | Spring Boot, SQLite | First run, rules, job history and replay |
| [Two local nodes](compose.yaml) | MySQL leases, Redis wake-ups and heartbeats | Idempotent delivery and checkpoint recovery on one host |
| [Full stack](docs/deployment.md) | Two nodes, Python router, four local model servers and a separate Docker worker | Model collaboration, hybrid retrieval, follow-ups and repair |

The [MCP stdio bridge](mcp/stdio.mjs) also exposes tools for working with diagnosis jobs. See [architecture](docs/architecture.md) for the component diagram and [development](docs/development.md) for automated checks.

## Scope and safeguards

- **Local use only.** The workbench has no multi-tenant authentication. Keep ports on loopback and remove secrets before submitting logs or source.
- **Bounded repair.** Submit one Java file and expected stdout. The worker tests the original, then up to three single-line edits in disposable, network-disabled containers. It leaves your repository untouched.
- **Review the evidence.** Passing one output assertion only covers that case. Read the patch and run the project's own test suite. [What was tested](docs/evaluation.md)

## License and credits

[MIT](LICENSE) covers the TraceLens code. Third-party dependencies and separately downloaded models retain their own licenses. Built with [AgentScope Java](https://github.com/agentscope-ai/agentscope-java). [AgentDuet](https://github.com/zhongqi-nku/AgentDuet) inspired the collaboration pattern and documentation layout.
