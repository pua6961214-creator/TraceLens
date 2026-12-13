"""Exercise real MySQL fencing and interrupt only tracelens_py's Redis container.

Use --web on the running Python nodes, or --inject with both Python nodes
stopped. The cluster uses its own loopback ports and volume. Neither exercise
requires model downloads.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "python")]
import cluster
import diagnosis
from memory import Memory
from store import Store, StoreError, Superseded


def check(value, label):
    if not value:
        raise RuntimeError(label)


class WorkerLost(Exception):
    """Interrupt after the first committed graph node, without changing SQL status."""


def run_graph(store, work, stop_after_read=False):
    def emit(name, detail, state):
        if not isinstance(detail, str):
            detail = json.dumps(detail, ensure_ascii=False)
        store.record(work, name, detail, state)
        if stop_after_read and name == "read_log":
            raise WorkerLost()

    return diagnosis.run(work["sample"], work["mode"], work["checkpoint"],
                         Memory(store, endpoint=""), emit)


def open_store(stack, name):
    with patch.dict(os.environ, cluster.environment(name)):
        s = Store(cluster.STATE / name)
    stack.callback(s.close)
    check(s.shared and s.bus and s.bus.status() == "UP", "MySQL and Redis must be available")
    return s


def web_check():
    for node in cluster.NODES:
        check(cluster.healthy(node), f"{node} is not ready. Run python cluster.py start")
    ports = list(cluster.NODES.values())
    token = "web-" + uuid.uuid4().hex
    sample = {
        "title": "跨节点规则诊断 · Python 函数改名",
        "log": "Traceback (most recent call last):\nNameError: name 'normalize' is not defined",
        "diff": "@@ parser.py @@\n-def normalize(value):\n+def clean(value):",
        "tests": "",
    }

    def api(port, suffix, payload=None):
        body = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/jobs{suffix}", data=body,
                                     headers={"Content-Type": "application/json", "Idempotency-Key": token})
        with cluster.HTTP.open(req, timeout=15) as response:
            return json.load(response)

    with ThreadPoolExecutor(max_workers=20) as pool:
        jobs = list(pool.map(lambda p: api(p, "?mode=rules", sample), ports * 10))
    unique = {j["id"] for j in jobs}
    check(len(unique) == 1, "duplicate task created")
    job_id = jobs[0]["id"]
    path = "/" + job_id
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        job = api(ports[1], path)
        if job["status"] not in ("QUEUED", "RUNNING"):
            break
        time.sleep(.15)
    check(job["status"] == "SUCCEEDED" and job == api(ports[0], path), "job differs across nodes")
    finding = job["report"]["finding"]
    check(finding["label"] == "compile" and {"L2", "D2"} <= set(finding["evidence"]), "bad evidence")
    first, second = [api(p, path + "/history") for p in ports]
    check(first == second, "event history differs across nodes")
    events = [e["name"] for e in first]
    for event in ("queue", "start", "read_log", "read_diff", "done"):
        check(events.count(event) == 1, f"expected exactly one {event}")
    cursor = first[2]["seq"]
    check(api(ports[1], path + f"/history?after={cursor}") == first[3:], "cursor mismatch")
    stream = urllib.request.Request(f"http://127.0.0.1:{ports[0]}/api/jobs{path}/events",
                                    headers={"Last-Event-ID": str(cursor)})
    with cluster.HTTP.open(stream, timeout=8) as response:
        replay = [json.loads(row[6:]) for row in response if row.startswith(b"data: ")]
    check(replay == first[3:], "SSE resume mismatch")
    try:
        api(ports[0], "?mode=rules", dict(sample, log="different"))
    except urllib.error.HTTPError as exc:
        check(exc.code == 409, "wrong conflict response")
        exc.close()
    else:
        raise RuntimeError("conflicting key accepted")
    result = dict(jobId=job_id, nodes=list(cluster.NODES), requests=len(jobs), uniqueTaskIds=1,
                  events=events, evidence=finding["evidence"], sharedHistory=True,
                  conflictingRetry=409, replayed=len(replay))
    encoded = json.dumps(result, indent=2)
    (cluster.STATE / "web-check.json").write_text(encoded + "\n", encoding="utf8")
    print(encoded)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--inject", action="store_true", help="allow isolated Redis interruption")
    mode.add_argument("--web", action="store_true", help="verify both live Python web nodes")
    if parser.parse_args().web:
        return web_check()
    if any(cluster.listening(port) for port in cluster.NODES.values()):
        raise SystemExit("Stop the Python web nodes before running the fault drill")
    cluster.start_infra()
    sample = {"title": "Cluster lease test", "log": "ModuleNotFoundError: missing_module",
              "diff": "", "tests": ""}
    token = "check-" + uuid.uuid4().hex
    output = {"requests": 20, "nodes": ["check-a", "check-b"]}
    with ExitStack() as stack:
        a, b = [open_store(stack, node) for node in output["nodes"]]
        with a._tx() as tx:
            if tx.one("SELECT id FROM tl_jobs WHERE status IN ('QUEUED','RUNNING') LIMIT 1"):
                raise SystemExit("Cluster has active work. Leaving the existing tasks alone.")
        with ThreadPoolExecutor(max_workers=10) as pool:
            jobs = list(pool.map(lambda s: s.submit(token, sample, "rules"), [a, b] * 10))
        output["uniqueTaskIds"] = len(set(jobs))
        check(output["uniqueTaskIds"] == 1, "duplicate task created")
        job = jobs[0]
        try:
            b.submit(token, sample, "agent")
        except StoreError as exc:
            output["conflictingRetry"] = exc.status
        check(output.get("conflictingRetry") == 409, "wrong duplicate-conflict status")

        a.bus.signal(job)
        b.bus.wait()
        work = a.claim()
        check(work and work["id"] == job and a.renew(work), "cannot claim or renew task")
        try:
            run_graph(a, work, stop_after_read=True)
        except WorkerLost:
            pass
        else:
            raise RuntimeError("missed the interruption point")
        check(b.claim() is None, "a live lease was stolen")

        # No timer renews the first lease. Let MySQL's clock expire it,
        # keeping A connected so we can test a real late write after B claims.
        deadline = time.monotonic() + 22
        other = None
        while time.monotonic() < deadline and other is None:
            time.sleep(.3)
            other = b.claim()
        check(other and other["id"] == job and other["attempt"] == 2, "lease recovery failed")
        checkpoint = other["checkpoint"]
        check(checkpoint["phase"] == "verify" and sample["log"] in checkpoint["obs"]["read_log"],
              "lost a committed graph state")
        try:
            a.record(work, "bad", "late write", {})
        except Superseded:
            output["lateWriteBlocked"] = True
        check(output.get("lateWriteBlocked") and not a.complete(work, {}, None), "stale write succeeded")
        report = run_graph(b, other)
        output["label"] = report["finding"]["label"]
        check(output["label"] == "dependency" and report["evidence"] == {"L1": sample["log"]},
              "incorrect graph result")
        check(b.complete(other, report, None), "fresh write failed")
        check(a.get(job)["report"] == report, "report differs across nodes")
        trace = b.events(job)
        output["events"] = [e["name"] for e in trace]
        output["attempts"] = a.get(job)["attempt"]
        check(output["events"] == ["queue", "start", "read_log", "start", "verify", "retrieve", "done"],
              "unexpected replay")
        check([e["detail"].split()[0] for e in trace if e["name"] == "start"] == output["nodes"],
              "missing takeover")
        check(a.events(job, trace[2]["seq"]) == trace[3:], "incorrect cursor replay")

        def ask(s):
            try:
                return s.append_turn(job, "q", "a", ["L1"], 0)["number"]
            except StoreError as exc:
                return exc.status
        with ThreadPoolExecutor(2) as pool:
            output["chatVersions"] = sorted(pool.map(ask, [a, b]))
        check(output["chatVersions"] == [1, 409] and len(a.turns(job)) == 1, "chat CAS failed")
        note = b.save_note("test", "cluster cache", job)
        try:
            a.put_vectors([(note["id"], "x", b"\x00\xff\x80")])
            check(b.vectors()[note["id"]] == ("x", b"\x00\xff\x80"), "binary MySQL cache corrupted")
        finally:
            b.delete_note(note["id"])
        check(note["id"] not in a.vectors(), "deleted vector persisted")

        # SQL remains authoritative while the optional wake-up service is down.
        try:
            cluster.compose("stop", "redis")
            a.bus.heartbeat()
            output["redisDuringFault"] = a.bus.status()
            check(output["redisDuringFault"] == "DEGRADED", "Redis did not degrade")
            second = a.submit(token + "-fallback", sample, "rules")
            a.bus.signal(second)
            b.bus.wait()
            claim = b.claim()
            check(claim and claim["id"] == second and b.complete(claim, run_graph(b, claim), None),
                  "SQL fallback failed")
            output["mysqlFallback"] = a.get(second)["status"]
        finally:
            cluster.compose("up", "-d", "--wait", "redis")
        b.bus.heartbeat()
        output["redisRecovery"] = b.bus.status()
        check(output["redisRecovery"] == "UP", "Redis failed to restart")

        # Remove only the two synthetic jobs created with this run's random key.
        with a._tx(True) as tx:
            for key, identifier in ((token, job), (token + "-fallback", second)):
                tx.execute("DELETE FROM tl_events WHERE id=?", identifier)
                tx.execute("DELETE FROM tl_chat WHERE job_id=?", identifier)
                tx.execute("DELETE FROM tl_jobs WHERE id=? AND delivery=?", identifier, key)
    encoded = json.dumps(output, ensure_ascii=False, indent=2)
    (cluster.STATE / "check.json").write_text(encoded + "\n", encoding="utf8")
    print(encoded)


if __name__ == "__main__":
    main()
