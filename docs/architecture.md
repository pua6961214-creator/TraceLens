# How TraceLens runs a job

TraceLens has two separate workflows. A **diagnosis** reads submitted CI artifacts and produces a finding with line references. A **repair** compiles a copy of one Java file, proposes edits and checks the output. A diagnosis never launches a repair automatically.

## Runtime

The [Spring Boot application](../src/main/java/dev/tracelens/TraceLens.java) serves the [web workbench](../src/main/resources/static/index.html), accepts jobs and runs two workers per instance. The diagram shows the full configuration. A local rules-only run needs just the application and SQLite.

```mermaid
flowchart TD
    UI["Browser or HTTP client"] --> API["Spring WebFlux API"]
    MCP["MCP stdio bridge"] --> API
    API --> DB[("SQLite or MySQL")]
    DB -->|"events"| API
    API -->|"server-sent events"| UI
    API -.->|"cluster wake-up"| Redis["Redis"]
    Redis -.-> Worker["Java worker"]
    Worker <-->|"claim, checkpoint, complete"| DB
    Worker -->|"diagnosis"| Agent["AgentScope Harness"]
    Agent -->|"Pilot opinions"| Router["Python inference router"]
    Agent --> Memory["Note retrieval"]
    Memory --> DB
    Memory --> Embed["Optional embedding model"]
    Worker -->|"repair"| Repair["Java repair loop"]
    Repair -->|"patch proposal"| Router
    Router --> Models["Local chat models"]
    Repair <-->|"file queue"| Broker["Host verification worker"]
    Broker --> Sandbox["One disposable container per check"]
```

## Following a diagnosis

Consider a log that reports a missing `normalize` method. A diff shows its declaration was removed and a new `clean` method was added. TraceLens keeps those two changes separate so a reviewer can distinguish the old name from the new one.

1. **Read the log.** [Agent.java](../src/main/java/dev/tracelens/Agent.java) exposes three read-only tools for the supplied material. They return bounded windows with original line numbers, such as `L2` for a log, `D7` for a diff or `T4` for a test report. The harness disables built-in shell, filesystem and web tools.
2. **Collect two opinions.** In `pilot` mode, [PilotPlanner](../src/main/java/dev/tracelens/PilotPlanner.java) requests the analyst and reviewer sequentially. In round one, both see the same source material and neither sees the other opinion. The [Python router](../python/pilot.py) prefers Ministral 3 3B for analysis and Qwen2.5-Coder 1.5B for review when both are online. It retries other available backends on transport or parsing errors and records the model used.
3. **Choose the next observation.** Each opinion includes a label, references and a request for an available tool or a finish decision. Java checks references against material already read. The shared board combines requests, records disagreements and can select an unread artifact if the models disagree. A missing symbol can trigger `read_diff` here. The next prompts prioritize new material and previously cited lines alongside a short summary of the preceding round.
4. **Stop and verify.** Once no probes remain, the planner can stop from round two onward. Agreement requires different model names and the same non-`unknown` label. A `test` finding also requires a test reference. The planner stops on an unchanged pair of labels, reference sets and observed sources, or at round four. Without agreement it proposes `unknown`. The [rule checks](../src/main/java/dev/tracelens/RulePlanner.java) can request additional evidence or override a proposal. The journal preserves the correction. Every final diagnosis must cite a log line.

The four-round limit applies to Pilot discussion. The enclosing harness has a separate six-step budget. A valid reference confirms the source exists. A reviewer still needs to check whether it supports the explanation.

### Notes and follow-up questions

[Memory](../src/main/java/dev/tracelens/Memory.java) combines keyword matches and optional cosine similarity, then reranks by error signals and title matches. [VectorIndex](../src/main/java/dev/tracelens/VectorIndex.java) caches normalized 1,024-dimensional document vectors in SQL, keyed by note ID and a fingerprint of the model version and indexed text. It scans cached vectors exactly and fills up to 12 missing entries per query. If the embedding service fails, keyword retrieval remains available. Retrieved notes provide background and cannot substitute for cited CI lines.

Follow-up questions use the completed diagnosis, cited evidence, adjacent diff lines where available and retrieved notes. Java loads up to 30 turns for the job. Python keeps up to three recent pairs and extracts a short brief from earlier turns. The prompt budget uses UTF-8 byte estimates. Each write checks the expected turn number to detect concurrent replies.

## Job ownership and recovery

[Store](../src/main/java/dev/tracelens/Store.java) persists job state, checkpoints and an ordered event journal. The local configuration uses a single SQLite database. The [Compose deployment](../compose.yaml) runs two application instances sharing MySQL on one host.

| Event | Behavior |
| --- | --- |
| Repeat submission | The same `Idempotency-Key`, sample and mode return the same job ID. Changing the sample or mode under that key returns HTTP 409. |
| Worker claims a job | MySQL uses `FOR UPDATE SKIP LOCKED`. Each claim increments the attempt number. Writes require a running job, a matching attempt and an unexpired lease. |
| Worker stops responding | A new worker can reclaim the job after lease expiry and reuse committed observations. An in-flight model request or sandbox run may repeat. A third expired execution ends automatic recovery. |
| Redis is unavailable | [ClusterBus](../src/main/java/dev/tracelens/ClusterBus.java) carries wake-ups and node heartbeats. Workers still poll MySQL for durable work. |
| Browser reconnects | `GET /api/jobs/{id}/events` resumes after `Last-Event-ID` or the `after` query parameter. The history endpoint also supports `after`. |

## Repair and execution boundaries

[Repair.java](../src/main/java/dev/tracelens/Repair.java) accepts a single `Main.java` in the `log` field and expected standard output in `tests`. It checks the original program first. A failing check can lead to up to three single-line proposals, including rejected edits. Every accepted version runs in a fresh container. The original files stay untouched.

The [verification worker](../python/sandbox_worker.py) receives source and expected output through a file queue. Only this host process launches Docker. It runs fixed Java 21 commands with annotation processing disabled, no network, a non-root user, a read-only root filesystem and a 40 MiB temporary filesystem. Each check has one CPU, 320 MiB of memory, eight seconds to compile and four seconds to execute.

**Read the finding as well as the job status.** A completed repair job can return `unresolved`. A `fixed` result means the last program matched the supplied output after line-ending normalization and removal of trailing whitespace. This includes an original program that already passed. Additional inputs still need independent tests.

## Local integrations and data

The [Node.js MCP bridge](../mcp/stdio.mjs) talks to the standalone API on loopback port 8787. It exposes `submit_ci`, `get_ci_report` and `get_ci_trace`. Clients can submit text for diagnosis and read results. The bridge does not accept arbitrary URLs, local file paths or repair requests.

Keep the service and queue on a trusted machine. The workbench has no per-user access control. Submitted logs, source copies, trace details and chat history can persist in SQL and appear in exported reports. Remove secrets before submission and review the configured model endpoints before sending private data.
