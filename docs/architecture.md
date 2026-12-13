# How TraceLens runs a job

TraceLens runs two independent Python workflows. A **diagnosis** reads submitted CI text and returns a finding with line references. A **repair** checks a copy of `main.py` against expected standard output. Only an explicit `mode=repair` request starts a repair.

## Runtime and ownership

[FastAPI](../python/app.py) serves the [web workbench](../web/index.html) and starts two job workers per process. A local rules run needs only the application and SQLite. The dotted connections show optional services.

```mermaid
flowchart LR
    UI["Web workbench"] -->|"HTTP"| API["FastAPI"]
    MCP["MCP stdio bridge"] -.-> API
    API -->|"SSE replay"| UI
    API <-->|"submit, control, read"| SQL[("SQLite or MySQL")]
    API -.->|"wake up"| Redis["Redis"]
    Redis -.-> Workers["Python workers"]
    Workers <-->|"claim, checkpoint, finish"| SQL
    Workers --> Diagnosis["Diagnosis graph"]
    Workers --> Repair["Repair graph"]
    Diagnosis --> Tools["Read-only evidence tools"]
    Diagnosis --> Memory["Notes and follow-up context"]
    API -->|"ask"| Memory
    Memory <--> SQL
    Memory -.-> Embeddings["Embedding endpoint"]
    Diagnosis -.-> Chat["LangChain ChatOpenAI"]
    Memory -.-> Chat
    Repair -.-> Chat
    Chat -.-> Models["Local model endpoints"]
    Repair <-->|"file queue"| Broker["Verification worker"]
    Broker --> Docker["Fresh Python container"]
```

- **LangChain** supplies the [evidence tools](../python/evidence.py), the [chat client](../python/models.py) and the [embedding interface](../python/memory.py). The chat adapter passes a response schema when requested, limits concurrent calls and records token counts and latency.
- **LangGraph** runs two compiled `StateGraph` workflows in the worker process. Each uses a typed state and conditional edges. The graph chooses which node may run next. A model can request an available observation or propose an edit. The Python nodes validate and perform those actions.
- **SQL** stores submitted material, job status, graph snapshots, ordered events, reports, notes and chat turns. [Store.record](../python/store.py) commits an event and its JSON snapshot in one transaction. The application owns checkpointing. On resume, the worker invokes the graph with the saved state and the entry edge follows its `phase`.

## Decisions inside the graphs

The diagram follows a fresh `pilot` diagnosis and a separate repair. Each arrow represents a decision or transition. Both paths can resume at a saved node.

```mermaid
flowchart TD
    subgraph Pilot["Pilot diagnosis"]
        Log["Read log and retrieve notes"] --> Plan["Plan round"]
        Plan --> Read["Read pending artifacts and prepare context"]
        Read --> Analyst["Analyst opinion"]
        Analyst --> Reviewer["Reviewer opinion"]
        Reviewer --> Board{"Merge requests and compare evidence"}
        Board -->|"new probe or another round"| Plan
        Board -->|"stop"| Verify["Check draft against rules"]
        Verify -->|"missing evidence"| Extra["Read remaining artifact"]
        Extra --> Verify
        Verify -->|"valid citations"| Report["Save finding, evidence and guide"]
    end
    subgraph Repair["Python repair"]
        Source["Original main.py"] --> Check{"Check in Docker"}
        Check -->|"failure with budget left"| Propose["Request a one-line edit"]
        Propose --> Apply{"Validate edit"}
        Apply -->|"accepted"| Check
        Apply -->|"rejected with budget left"| Propose
        Apply -->|"budget exhausted"| Unresolved["Unresolved"]
        Check -->|"timeout or exhausted"| Unresolved
        Check -->|"output matches"| Fixed["Fixed"]
    end
```

### Diagnosis

1. [`diagnosis.py`](../python/diagnosis.py) starts with `read_log`. The other tools, `read_diff` and `read_tests`, exist only when their inputs are present. Each tool returns bounded text with original line numbers. The graph rejects repeated reads and enforces a six-read ceiling. No shell or filesystem tool is registered.
2. [`pilot.py`](../python/pilot.py) routes analyst and reviewer calls to available models, preferring different backends. The roles run sequentially. Each receives the same round's evidence and a summary of the previous round. The reviewer does not see the analyst's current conclusion. Later prompts prioritize new material and previously cited lines.
3. The shared board combines requests and compares labels and citations. Agreement requires two distinct model names and the same known label. A test failure also needs a test reference. Pilot stops after agreement with no remaining probes, unchanged judgments and evidence, or four rounds. Without agreement the draft remains `unknown`.
4. [`evidence.py`](../python/evidence.py) can request more evidence or correct a draft. The journal records corrections as `guard` events. Every final finding must cite a log line. In the [rename example](../cases/00.json), `L4` identifies the missing name and `D2` shows the deleted definition. A valid line ID confirms the line exists. Its relevance still needs review.

Other modes share the evidence checks. `rules` uses deterministic checks alone. `qwen` adds a model review after validation. `council` fixes the discussion at two rounds. [`duet`](../python/duet.py) runs an analyst followed by a reviewer on a shared model. `agent` and `ollama` use the single-agent path.

### Retrieval and follow-up

[`memory.py`](../python/memory.py) ranks notes by lexical signals and optional cosine similarity. SQL caches document vectors by note ID and a fingerprint of the embedding version and indexed text. Retrieval falls back to keywords when embeddings are unavailable. Notes provide context, while citations must point to submitted evidence. Follow-up questions use the completed diagnosis, nearby diff lines and recent job history. A stale turn count returns HTTP 409.

### Repair

[`repair.py`](../python/repair.py) takes source in `log`, expected output in `tests` and an empty `diff`. It checks the original first. Up to three single-line proposals are allowed, including rejected edits. The graph tracks source hashes to reject repeated versions. A failed model proposal can end the run as `unresolved`. A verification infrastructure failure fails the job.

Only [`sandbox_worker.py`](../python/sandbox_worker.py) launches Docker. The API and worker must share the same trusted queue directory. Each version enters a fresh `python:3.12-alpine` container over standard input. The container has no network or host mounts, runs as a non-root user and has a read-only root filesystem with a 40 MiB temporary filesystem. It gets one CPU, 320 MiB of memory, eight seconds for syntax checking and four seconds to run.

`SUCCEEDED` means the workflow completed. `fixed` means the last version matched the supplied output after newline normalization and trimming trailing whitespace. An already passing original also qualifies. The [two-failure example](../examples/README.md) shows why a second input is useful.

### Follow-up answers

A chat turn belongs to one completed diagnosis. For simple requests for a missing symbol or a list of citations, [pilot.py](../python/pilot.py) can extract an exact answer from the recorded lines. The UI identifies this source. Other questions use the model with a bounded history. For a Python NameError accompanied by an adjacent definition rename with matching parameters, a narrow rule checks for reversed repair advice and unsupported line citations. Corrected replies carry a source marker. These checks cannot guarantee that a suggested change preserves program behavior.

## Recovery and deployment limits

| Situation | Behavior |
| --- | --- |
| Duplicate submission | The same `Idempotency-Key`, sample and mode return the existing job ID. Different content under that key returns HTTP 409. |
| Concurrent workers | MySQL uses `FOR UPDATE SKIP LOCKED` for claims. A write requires the current attempt, a running job and an unexpired lease. A separate thread renews the lease. |
| Pause or worker loss | A new claim reuses committed results. A model call or container check still in flight may repeat. An expired third attempt ends automatic recovery. |
| Redis outage | Redis carries wake-ups and node heartbeats. Workers can still poll SQL for pending jobs. |
| Browser reconnect | `GET /api/jobs/{id}/events` resumes from `Last-Event-ID` or `after`. The history endpoint also accepts `after`. |

Use [loopback or a trusted deployment](deployment.md). The [MCP bridge](../mcp/stdio.mjs) talks to the local API on port 8887 by default. The workbench has no per-user access control. Redact secrets before submitting logs or source. Job history and exports can contain original material, retrieved notes and model output.
