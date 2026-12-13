# Run TraceLens locally

[Project overview](../README.md) and [简体中文](../README_ZH.md)

The Python application serves both the FastAPI API and the Chinese workbench. LangGraph runs the diagnosis and repair workflows. Start with the standalone process for rules and replay, then add only the services you need. Run all commands from the repository root.

| Setup | What runs | Where to open it |
| --- | --- | --- |
| Standalone | One host process and a local SQLite database | [Workbench](http://127.0.0.1:8887/) |
| Local cluster | Two host processes sharing MySQL and Redis in Docker | [Node A](http://127.0.0.1:8891/) and [Node B](http://127.0.0.1:8892/) |
| Optional for either setup | Model servers for collaboration, retrieval and follow-ups, plus a separate Docker worker for Python repair | Use the same workbench |

Keep the services on loopback on a trusted machine. TraceLens has no multi-user authorization. Remove sensitive information before submitting logs, diffs, test results or source code. Database rows, chat history, repair requests and exported reports can all contain the submitted material.

## 1. Prepare Python 3.12

Use the same project environment for all processes. Dependencies are pinned in [requirements.txt](../requirements.txt). The first installation needs network access.

**Windows PowerShell**

~~~
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
~~~

If you use uv to manage Python, you can create the environment with **uv venv --python 3.12 --seed .venv** and then use the same pip command.

**Linux**

~~~sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
~~~

## 2. Check a standalone diagnosis

Leave **TL_MYSQL_HOST** unset for SQLite. On Windows run **.\start.cmd** and use **.\stop.cmd** to stop the managed server. For a foreground process, run one of the following commands and stop it with Ctrl+C.

~~~powershell
.\.venv\Scripts\python.exe python/app.py
~~~

~~~sh
.venv/bin/python python/app.py
~~~

Open the [health endpoint](http://127.0.0.1:8887/api/health). Expect **status** to be UP, **runtime** to be LangChain + LangGraph, **storage** to be SQLite and **redis** to be OFF. The flags for optional features depend on available endpoints and the repair worker.

Open [the workbench](http://127.0.0.1:8887/), click **新建诊断**, select **规则基线** and a built-in example, then click **开始诊断**. Inspect the cited lines and the sequence of tools. This path needs neither Docker nor model weights.

SQLite state lives in **data/tracelens-python.db**. To run an independent foreground instance, set **TL_DATA** to another private directory and **TL_PORT** to a free loopback port. Older databases are left in place. The optional [MCP bridge](../mcp/stdio.mjs) uses Node.js 20+ and reads **TL_PORT**, defaulting to 8887.

## 3. Check Docker for the cluster or repair

On Linux, use a running Docker Engine and the Compose v2 plugin. The scripts use the Docker CLI available to the current user. The cluster launcher uses Compose's **--wait** option.

On Windows, [cluster.py](../cluster.py) and the [verification worker](../python/sandbox_worker.py) use a WSL 2 distribution named **TraceLensLab**. Its Docker daemon must be running, Docker Compose must be available inside the distribution, and the repository must be on a drive visible to WSL. Check from PowerShell before proceeding.

~~~powershell
wsl.exe --list --verbose
wsl.exe -d TraceLensLab -u root --exec docker info
wsl.exe -d TraceLensLab -u root --exec docker compose version
wsl.exe -d TraceLensLab -u root --cd "$PWD" --exec ls compose.yaml
~~~

If the distribution is missing, provision it first or run the application and Docker together on Linux. The cluster launcher never imports a distribution or starts a Docker daemon.

## 4. Run the two-node cluster

The [Compose file](../compose.yaml) defines only MySQL 8.4 and Redis 7.4. The project name is **tracelens_py**. MySQL listens on 127.0.0.1 port 13316 and Redis on port 16381. The launcher creates the credentials, waits for both services, and starts two Uvicorn processes in the project environment. On Windows you can use **.\cluster-start.cmd** and **.\cluster-stop.cmd** after setting up the environment.

~~~powershell
.\.venv\Scripts\python.exe cluster.py start
.\.venv\Scripts\python.exe cluster.py status
Invoke-RestMethod http://127.0.0.1:8891/api/health
Invoke-RestMethod http://127.0.0.1:8892/api/health
~~~

On Linux use **.venv/bin/python cluster.py start** and **.venv/bin/python cluster.py status**. You should see **py-a** on 8891 and **py-b** on 8892 with **storage=MySQL** and **redis=UP**. Both processes read the same job, event, chat, note and vector tables. The standalone SQLite history remains separate.

Each node has two job workers. The launcher sets **TL_LEASE_MS** to 12000. A separate thread renews the active lease every four seconds. A later attempt can reuse committed graph state after the previous lease expires. A model call or container run that had not committed its result may repeat. Both nodes use the same host and database, so the recovery drill covers application-worker failures on one machine.

### Check shared history and idempotency

Run the following against the live Python cluster. It submits a single synthetic Python failure twenty times across both ports with one delivery key. The script checks the common job ID, a 409 conflict for changed input, equal event histories and SSE resume. It leaves one demonstration job in the workbench. No model call is required.

~~~powershell
.\.venv\Scripts\python.exe tests/cluster_check.py --web
~~~

### Optional recovery drill

Use an idle development cluster. This drill temporarily stops the Python cluster's Redis container. It requires both Python web ports to be free and refuses to proceed if queued or running jobs are present. Allow running jobs to finish before stopping the nodes.

~~~powershell
.\.venv\Scripts\python.exe cluster.py stop
.\.venv\Scripts\python.exe tests/cluster_check.py --inject
.\.venv\Scripts\python.exe cluster.py start
~~~

The [drill](../tests/cluster_check.py) brings up the database containers, then runs the rules graph with two independent Store instances. It interrupts the first execution after the log checkpoint and lets its 12-second lease expire. The second instance resumes at verification. The drill checks that a late write fails, tests concurrent chat writes, stops Redis briefly, and runs another diagnosis using MySQL. It restores Redis and removes its own synthetic jobs after success. The command **cluster.py infra** starts the databases alone.

### State and shutdown

- **data/py-cluster/cluster.env** contains generated passwords. Keep the file with the matching MySQL volume. Regenerating it will not change an initialized database password. Do not publish the file or expanded Compose configuration.
- **data/py-cluster/py-a.log** and **py-b.log** record startup errors. Check **web-check.json** and **check.json** in the same directory for the most recent successful exercises.
- Use **python cluster.py stop** from the activated environment to request node shutdown, then stop MySQL and Redis. The SQL volume is retained. The command leaves the independent standalone server, model servers and repair worker running.
- Use a single checkout for each running stack. A second checkout with the same Compose project name can reuse the containers and volume while generating different credentials.

## 5. Reuse or start local inference

If compatible endpoints already run on the defaults, reuse them. Check the model IDs with **GET /v1/models** on each base URL. An API health response alone does not prove that two distinct models answered a job. Check the model names in the job's route events.

| Role | Default loopback port | Expected model ID | Base URL setting |
| --- | --- | --- | --- |
| Ministral 3 3B | 18793 | tracelens-strong | TL_STRONG_URL |
| Qwen2.5-Coder 1.5B | 18788 | tracelens-qwen | TL_MODEL_URL |
| Qwen2.5 0.5B | 18789 | tracelens-review | TL_REVIEW_URL |
| Qwen3 embeddings | 18790 | tracelens-embed | TL_EMBED_URL |

Set overrides before launching the application processes. Supply the base URL without **/v1**. For example, the default **TL_MODEL_URL** is **http://127.0.0.1:18788**. A missing embedding endpoint leaves keyword search available. The [routing code](../python/pilot.py) also supports a custom **TL_STRONG_ALIAS**.

To start your own [model containers](../compose.models.yaml), first verify that all four ports are free. The [download script](../setup-model.ps1) checks the weights and writes them under the sibling **../tools/** directory. On Windows with Docker inside TraceLensLab, use the following commands.

~~~powershell
.\setup-model.ps1
wsl.exe -d TraceLensLab -u root --cd "$PWD" --exec docker compose -f compose.models.yaml up -d
~~~

For a Linux Docker host, place the same verified **qwen.gguf**, **review.gguf**, **strong.gguf** and **embed.gguf** files under **../tools/**, then run the command below.

~~~sh
docker compose -f compose.models.yaml up -d
~~~

Allow the model servers to load their weights, then refresh the workbench. Check **pilot**, **council** and **embedding** in the health response. To stop only the model project you launched, use **docker compose -f compose.models.yaml stop** in the same Docker environment. Leave independently managed endpoints alone.

## 6. Verify Python patches in Docker

One trusted host worker can serve the standalone process and both cluster nodes. It uses **data/repair-queue/** by default. Start one worker per queue. If it is already running, skip the launch. The model must also be online for the UI to enable **修复验证**.

~~~powershell
wsl.exe -d TraceLensLab -u root --exec docker pull python:3.12-alpine
.\repair-start.ps1
~~~

On Linux, run the worker in a separate foreground terminal.

~~~sh
docker pull python:3.12-alpine
.venv/bin/python python/sandbox_worker.py
~~~

Refresh the page, check **repair=true** in the health response and submit the single-file example. The worker checks syntax and runs each version in a fresh, network-disabled container with a read-only root, a non-root user, one CPU, 320 MiB of memory and a bounded temporary directory. A passing result covers the supplied stdout assertion. Inspect the patch and run additional tests before applying it.

Stop the managed Windows worker with **.\repair-stop.ps1** or use Ctrl+C for a foreground worker. Wait for repair tasks to finish first. If customizing **TL_REPAIR_QUEUE**, set the same absolute directory for every application process and run the worker directly. The Windows management scripts expect the default queue.
