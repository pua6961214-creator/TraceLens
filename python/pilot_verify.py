"""Run one fixed Python repair demo through a running TraceLens Docker worker."""
import argparse
import json
import os
import time
import urllib.request
from pathlib import Path

out = Path(__file__).resolve().parents[1] / "reports"
http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
DEFAULT_PORT = int(os.getenv("TL_PORT", "8887"))


def api(port, path, data=None):
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("Invalid local port")
    url = f"http://127.0.0.1:{port}/api/{path}"
    req = urllib.request.Request(url, headers={"Content-Type": "application/json"},
                                 data=json.dumps(data).encode() if data is not None else None)
    with http.open(req, timeout=230) as res:
        return json.load(res)


def wait(mode, sample, port, peer):
    result = api(port, "jobs?mode=" + mode, sample)
    key = "jobs/" + result["id"]
    print(key, flush=True)
    until = time.monotonic() + 720
    while result["status"] in ("RUNNING", "QUEUED") and time.monotonic() < until:
        time.sleep(.5)
        result = api(peer, key)
    if result["status"] != "SUCCEEDED":
        raise RuntimeError(result.get("error") or result["status"])
    return result, api(peer, key + "/history")


def save_report(target, data):
    out.mkdir(exist_ok=True)
    (out / (target + ".json")).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=("retry", "pass", "assertion"), nargs="?", default="assertion")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--peer-port", type=int, help="Optional second instance sharing the same database")
    args = parser.parse_args()
    original = "def sum_values(a, b):\n    return a - b\n\n\nprint(sum_values(2, 3))\n"
    samples = {
        "retry": ("两阶段修复", original.replace("print(sum_values(", "print(old_sum("), "pilot-retry"),
        "pass": ("正确程序", original.replace("a - b", "a + b"), "pilot-clean"),
        "assertion": ("输出断言", original, "pilot-assertion"),
    }
    name, source, target = samples[args.case]
    job, events = wait("repair", dict(title=name, log=source, diff="", tests="5"),
                       args.port, args.peer_port or args.port)
    checks = [json.loads(e["detail"]) for e in events if e["name"] == "sandbox"]
    save_report(target, dict(job=job, history=events, checks=checks))
    statuses = [check["status"] for check in checks]
    label = job["report"]["finding"]["label"]
    print(name, statuses, label, flush=True)
    if not checks or statuses[-1] != "passed" or label != "fixed":
        raise RuntimeError("Final verification failed, review reports/" + target + ".json")
    if args.case == "pass" and (len(checks) != 1 or any(e["name"] == "patch" for e in events)):
        raise RuntimeError("The original program should have passed without a patch")
    if args.case == "retry" and statuses[:2] != ["runtime_error", "mismatch"]:
        raise RuntimeError("Unexpected repair path, inspect the verification history")


if __name__ == "__main__":
    main()
