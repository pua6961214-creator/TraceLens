# TraceLens

**A local CI investigation workbench built with Python, FastAPI, LangChain and LangGraph.**

[简体中文](README_ZH.md) · [Examples](examples/README.md) · [Architecture](docs/architecture.md) · [Deployment](docs/deployment.md) · [Evaluation](docs/evaluation.md) · [Development](docs/development.md)

Submit a build log, an optional diff and a test report. TraceLens follows the evidence, records disagreements between models and links the final diagnosis to the original lines. A separate repair workflow checks proposed Python edits against expected output in disposable Docker containers.

![Evidence and a recorded investigation](docs/images/diagnosis.png)

## Try the workbench

On Windows with Python 3.12 and the Python launcher installed, double-click [start.cmd](start.cmd). The launcher sets up a missing virtual environment and opens [the workbench](http://127.0.0.1:8887/). Use [stop.cmd](stop.cmd) to stop the managed API.

For a foreground process, run the following in a new virtual environment with Python 3.12 from the repository root.

```sh
python -m pip install -r requirements.txt
python python/app.py
```

Open **新建诊断** → **规则基线** and select the Python function rename. Follow the NameError on L4 back to the deleted declaration on D2. This first investigation only needs SQLite and the installed Python packages. The responsive interface is in Chinese. The [examples](examples/README.md) include equivalent API requests. Explore the [local API](http://127.0.0.1:8887/docs) or [health flags](http://127.0.0.1:8887/api/health).

## How it works

| Component | Responsibility |
| --- | --- |
| [Web UI](web/) and [FastAPI](python/app.py) | Launch, pause, resume, cancel and retry jobs. Replay ordered events over SSE. Export reports and inspect model disagreements. |
| [LangChain adapter](python/models.py) and [tools](python/evidence.py) | Call local OpenAI-compatible models. Restrict tool input to submitted material and check every cited line. |
| [LangGraph diagnosis](python/diagnosis.py) | Route analyst and reviewer turns, request more evidence, stop when judgments stabilize and validate the draft. The dynamic mode has a four-round limit. |
| [Knowledge and follow-ups](python/memory.py) | Combine lexical scores with optional 1024-dimensional embeddings, cache note vectors and tie follow-ups to the selected job. |
| [LangGraph repair](python/repair.py) and [Docker worker](python/sandbox_worker.py) | Validate the original program, request a bounded one-line patch and check the result in a new container. Stop after at most three proposals. |
| [Storage](python/store.py) | Save events and graph state together in SQL. Recover expired leases and reject late writes. Redis helps wake workers in the two-node setup. |

## Enable model-assisted features

Use the [deployment guide](docs/deployment.md) to reuse running inference endpoints or start the [optional model services](compose.models.yaml). The API, model servers, Docker verification worker and databases have independent lifecycles. Model weights are downloaded separately. The API and both agent workflows run in Python. Node.js 20+ is optional for the [MCP bridge](mcp/stdio.mjs) and integration checks.

- **Pilot** chooses online models, requests tools and keeps disagreements visible. Two turns by a single backend do not count as independent agreement.
- **Repair** accepts one Python file and a stdout expectation. Run the [two-error example](examples/repair/main.py) and inspect each change before downloading the corrected file. A matching example does not establish correctness on unseen inputs.
- **Local cluster** runs two application processes on ports 8891 and 8892 with a separate MySQL database and Redis. The standalone SQLite history stays independent. Both applications listen on loopback.

![Repair trace and Python verification](docs/images/repair.png)

## Checks

Run the unit suite from the activated environment. With the local API running, exercise event replay, request deduplication, the MCP bridge and the labelled fixtures.

```sh
python -m pytest -q
node integration.mjs
node evaluate.mjs rules
```

See [evaluation](docs/evaluation.md) for scope, optional Docker checks and follow-up tests. Use trusted local inputs and remove secrets from logs. This is a single-user development tool with no public authentication layer.

## License and credits

The TraceLens code is distributed under the [MIT license](LICENSE). Dependencies and separately downloaded models retain their own licenses. [AgentDuet](https://github.com/zhongqi-nku/AgentDuet) inspired the collaboration pattern and documentation layout.
