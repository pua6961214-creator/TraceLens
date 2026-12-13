"""Start two Python web nodes sharing an isolated MySQL/Redis Compose project.

Run with the project interpreter: python cluster.py start | status | stop.
"infra" brings up only the databases for tests/cluster_check.py.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.request

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "data" / "py-cluster"
SECRETS = STATE / "cluster.env"
NODES = {"py-a": 8891, "py-b": 8892}
ENV_KEYS = ("TL_PY_ROOT_PASS", "TL_PY_DB_PASS", "TL_PY_REDIS_PASS")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def credentials(*, create=False):
    if not SECRETS.exists():
        if not create:
            raise RuntimeError("Run python cluster.py infra or start first")
        STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(SECRETS, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="ascii", newline="\n") as f:
            for key in ENV_KEYS:
                f.write(f"{key}={secrets.token_hex(24)}\n")
    values = dict(line.split("=", 1) for line in SECRETS.read_text("ascii").splitlines() if line)
    if set(values) != set(ENV_KEYS) or not all(values.values()):
        raise RuntimeError("Incomplete cluster.env in data/py-cluster")
    return values


def environment(node):
    values = credentials()
    return {
        "TL_NODE": node, "TL_LEASE_MS": "12000",
        "TL_DATA": str(STATE / node),
        "TL_MYSQL_HOST": "127.0.0.1", "TL_MYSQL_PORT": "13316",
        "TL_MYSQL_USER": "tracelens_python", "TL_MYSQL_DATABASE": "tracelens_python",
        "TL_MYSQL_PASSWORD": values["TL_PY_DB_PASS"],
        "TL_REDIS_HOST": "127.0.0.1", "TL_REDIS_PORT": "16381",
        "TL_REDIS_PASSWORD": values["TL_PY_REDIS_PASS"],
    }


def compose(*args):
    # Use a fixed project, file and env file. Do not operate on the old stack
    # even if the calling shell inherited another COMPOSE_PROJECT_NAME.
    prefix = (["wsl.exe", "-d", "TraceLensLab", "-u", "root", "--cd", str(ROOT), "--exec"]
              if os.name == "nt" else [])
    cmd = [*prefix, "docker", "compose", "-p", "tracelens_py", "-f", "compose.yaml",
           "--env-file", "data/py-cluster/cluster.env", *args]
    env = {k: v for k, v in os.environ.items() if k not in ENV_KEYS}
    result = subprocess.run(cmd, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                            capture_output=True, creationflags=NO_WINDOW, timeout=240)
    if result.returncode:
        message = result.stderr.decode("utf8", "replace").replace("\x00", "").strip()
        for val in credentials().values():
            message = message.replace(val, "[redacted]")
        raise RuntimeError("Docker Compose failed. Check the local Docker engine.\n" + message[-1200:])
    return result.stdout.decode("utf8", "replace").strip()


def start_infra():
    credentials(create=True)
    compose("up", "-d", "--wait", "--wait-timeout", "140", "mysql", "redis")
    print("tracelens_py   MySQL 127.0.0.1:13316   Redis 127.0.0.1:16381", flush=True)


def listening(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def healthy(node):
    try:
        with HTTP.open(f"http://127.0.0.1:{NODES[node]}/api/health", timeout=6) as r:
            data = json.load(r)
        return data["node"] == node and data["storage"] == "MySQL" and data["status"] == "UP"
    except (OSError, KeyError, TypeError, ValueError):
        return False


def marker(node):
    return STATE / f"{node}.run"


def serve(node):
    # A process watches only its own nonce. Removing it requests graceful
    # shutdown without ever sending signals to potentially reused PIDs.
    import uvicorn
    nonce = os.environ["TL_CLUSTER_NONCE"]
    port = NODES[node]
    server = uvicorn.Server(uvicorn.Config("app:app", host="127.0.0.1", port=port,
                                           access_log=False, timeout_graceful_shutdown=12))
    sys.path.insert(0, str(ROOT / "python"))

    def monitor():
        while True:
            try:
                if marker(node).read_text("ascii") != nonce:
                    break
            except OSError:
                break
            time.sleep(.4)
        server.should_exit = True

    threading.Thread(target=monitor, daemon=True).start()
    server.run()


def start_node(node):
    port = NODES[node]
    if listening(port):
        if marker(node).exists() and healthy(node):
            return
        raise RuntimeError(f"Port {port} already in use, leaving it unchanged")
    nonce = secrets.token_hex(16)
    env = dict(os.environ, **environment(node), TL_PORT=str(port),
               TL_CLUSTER_NONCE=nonce, PYTHONUTF8="1", PYTHONUNBUFFERED="1")
    marker(node).write_text(nonce, "ascii")
    with (STATE / f"{node}.log").open("ab") as log:
        proc = subprocess.Popen([sys.executable, "-B", str(ROOT / "cluster.py"), "_serve", node],
                                env=env, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log,
                                stderr=subprocess.STDOUT, start_new_session=os.name != "nt",
                                creationflags=NO_WINDOW)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline and proc.poll() is None:
        if healthy(node):
            return
        time.sleep(.4)
    marker(node).unlink(missing_ok=True)
    raise RuntimeError(f"{node} did not become ready. See data/py-cluster/{node}.log")


def stop_nodes():
    owned = [n for n in NODES if marker(n).exists()]
    for node in owned:
        marker(node).unlink(missing_ok=True)
    deadline = time.monotonic() + 30
    while any(listening(NODES[node]) for node in owned):
        if time.monotonic() >= deadline:
            raise RuntimeError("A node is still busy. Databases left running.")
        time.sleep(.4)
    if any(listening(p) for p in NODES.values()):
        raise RuntimeError("Web ports are still occupied. Databases left running.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("infra", "start", "status", "stop", "_serve"))
    parser.add_argument("node", choices=NODES, nargs="?")
    args = parser.parse_args()
    if args.action == "_serve":
        if not args.node or not os.environ.get("TL_CLUSTER_NONCE"):
            parser.error("Use start to launch both nodes")
        serve(args.node)
        return
    if args.action == "stop":
        if SECRETS.exists():
            stop_nodes()
            compose("stop", "mysql", "redis")
        print("Stopped Python cluster. SQL data retained.")
        return
    if args.action in ("start", "infra"):
        start_infra()
        if args.action == "infra":
            return
        for node in NODES:
            start_node(node)
    elif SECRETS.exists():
        print(compose("ps"))
    for node, port in NODES.items():
        print(node, "UP" if healthy(node) else "OFF", f"http://127.0.0.1:{port}/")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        raise SystemExit(str(exc)) from None
