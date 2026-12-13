"""Compare CI diagnoses on fixed Python failures via a running local API.

Only the literal demo programs in fixtures() run locally. No user-defined script,
path, command or text is accepted. To test submitted code use the Docker worker.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def fixtures():
    with tempfile.TemporaryDirectory() as tmp:
        def failure(program):
            Path(tmp, "demo.py").write_text(program, encoding="utf8")
            proc = subprocess.run(
                [sys.executable, "-I", "-S", "-B", "-X", "utf8", "demo.py"],
                cwd=tmp, stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
            )
            if not proc.returncode:
                raise RuntimeError("Fixture unexpectedly succeeded")
            text = (proc.stdout + proc.stderr).decode("utf8", "replace")
            return text.replace(tmp, "<work>").replace("\\demo.py", "/demo.py").strip()

        def case(title, label, log, diff="", tests=""):
            return {"expected": label, "input": dict(title=title, log=log, diff=diff, tests=tests)}

        yield case("Python 括号缺失", "compile", failure("print(sum([1, 2])\n"))
        yield case("Python 缩进错误", "compile", failure("def parse():\nreturn 1\n"))
        yield case("Python 缺失依赖", "dependency", failure("import tracelens_absent_module_73b1\n"))
        yield case("Python 语法错误", "compile", failure("def total(items)\n    return sum(items)\n"))
        yield case("Python 函数改名", "compile", failure("def parse():\n    return 1\nprint(old_name())\n"),
                   "-def old_name():\n+def parse():")
        yield case("Python 单元测试", "test", "Tests run: 1, Failures: 1, Errors: 0", tests=failure(
            "import unittest\nclass T(unittest.TestCase):\n"
            "    def test_count(self): self.assertEqual(4, 5)\nunittest.main()\n"))
        yield case("证据不足", "unknown", "BUILD FAILURE\nProcess exited with code 1")
        yield case("只有警告", "unknown", "DeprecationWarning: legacy API\nBUILD FAILURE")


def evaluate(root, mode, index, row, timeout):
    started = time.monotonic()
    req = urllib.request.Request(
        root + "?mode=" + mode, json.dumps(row["input"]).encode(),
        {"Content-Type": "application/json", "Idempotency-Key": str(uuid.uuid4())},
    )
    with HTTP.open(req, timeout=15) as response:
        job = json.load(response)
    path = root + "/" + job["id"]
    deadline = started + timeout
    while job["status"] in ("QUEUED", "RUNNING") and time.monotonic() < deadline:
        time.sleep(.25)
        with HTTP.open(path, timeout=10) as response:
            job = json.load(response)
    elapsed = round((time.monotonic() - started) * 1000)
    timed_out = job["status"] in ("QUEUED", "RUNNING")
    with HTTP.open(path + "/history", timeout=10) as response:
        history = json.load(response)
    actual = ((job.get("report") or {}).get("finding") or {}).get("label")
    return dict(mode=mode, case=index, id=job["id"], actual=actual, ms=elapsed, history=history,
                status="TIMEOUT" if timed_out else job["status"], error=job.get("error"),
                match=job["status"] == "SUCCEEDED" and actual == row["expected"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=os.getenv("TL_PORT", "8887"))
    parser.add_argument("--out", default="rerun", help="Report name under reports/")
    parser.add_argument("--timeout", type=int, default=720, help="Per-job polling deadline in seconds")
    parser.add_argument("--modes", nargs="+", choices=("rules", "agent", "pilot", "duet", "council", "qwen"),
                        default=["rules"], help="Use --modes rules agent pilot for the local model comparison")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", args.out):
        parser.error("Invalid report name")
    if not 1 <= args.port <= 65535 or args.timeout < 1:
        parser.error("Invalid port or timeout")
    root = f"http://127.0.0.1:{args.port}/api/jobs"
    rows = list(fixtures())
    output = ROOT / "reports" / (args.out + ".json")
    output.parent.mkdir(exist_ok=True)
    report = {"cases": rows, "results": [], "summary": {}, "timeout_seconds": args.timeout}
    for mode in dict.fromkeys(args.modes):
        subset = []
        for index, row in enumerate(rows, 1):
            item = evaluate(root, mode, index, row, args.timeout)
            subset.append(item)
            report["results"].append(item)
            completed = [r for r in subset if r["status"] == "SUCCEEDED"]
            report["summary"][mode] = dict(
                total=len(subset), correct=sum(r["match"] for r in subset), completed=len(completed),
                timed_out=sum(r["status"] == "TIMEOUT" for r in subset),
                mean_ms=round(sum(r["ms"] for r in completed) / len(completed)) if completed else None,
            )
            output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
            print(mode, index, row["expected"], item["actual"], item["status"], flush=True)
    print(report["summary"])
    if any(r["status"] != "SUCCEEDED" for r in report["results"]):
        raise SystemExit("Some jobs failed or exceeded the polling deadline. Check the saved report.")


if __name__ == "__main__":
    main()
