"""Generate errors locally, then compare existing policies and the new workflow via public APIs."""
import argparse
import json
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
        def failed(cmd, file, src):
            Path(tmp, file).write_text(src, encoding='utf8')
            r = subprocess.run(cmd+[file], cwd=tmp, capture_output=True, timeout=20)
            assert r.returncode != 0, "fixture should have failed"
            text = (r.stdout+r.stderr).decode("utf8", "replace").replace(tmp, "<work>")
            return text.replace("\\demo.py", "/demo.py").strip()

        javac = ["javac", "-J-Duser.language=en", "-J-Duser.country=US"]
        def java(src):
            return failed(javac, "Demo.java", src)
        def py(src):
            return failed([sys.executable, "-I", "-X", "utf8"], "demo.py", src)

        def case(name, label, log, diff="", tests=""):
            return {"expected": label, "input":dict(title=name, log=log, diff=diff, tests=tests)}

        yield case("Java · 括号不完整", "compile", java("class Demo { int f() { return 1; }\n"))
        yield case("Java · 方法签名冲突", "compile", java("class Demo { void f() {} void f() {} }\n"))
        yield case("Python · 导入失败", "dependency", py("import tracelens_absent_module_73b1\n"))
        yield case("Python · 语法错误", "compile", py("def total(items)\n    return sum(items)\n"))
        yield case("Java · 方法改名", "compile", java("class Demo { int parse(){return 1;} int main(){ return oldName(); } }"),
                   "- int oldName(){return 1;}\n+ int parse(){return 1;}")
        yield case("Python · 单元测试", "test", "Tests run: 1, Failures: 1, Errors: 0",
                   tests=py("import unittest\nclass T(unittest.TestCase):\n    def test_count(self): self.assertEqual(4, 5)\nunittest.main()\n"))
        yield case("摘要 · 证据缺失", "unknown", "BUILD FAILURE\nProcess exited with code 1")
        yield case("摘要 · 编译版本", "jdk", "javac: error: release version 99 not supported")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8791)
    parser.add_argument("--out", default="rerun")
    parser.add_argument("--modes", nargs="+", default=["rules", "duet", "agent"])
    args = parser.parse_args()
    root = f"http://127.0.0.1:{args.port}/api/jobs"

    def get(path):
        with HTTP.open(root+path, timeout=10) as r:
            return json.load(r)

    rows = list(fixtures())
    output = ROOT / "reports" / (args.out+".json")
    output.parent.mkdir(exist_ok=True)
    report = {"cases": rows, "results": [], "summary": {}}
    for mode in args.modes:
        for index, row in enumerate(rows):
            req = urllib.request.Request(root+"?mode="+mode, json.dumps(row["input"]).encode(),
                        {"Content-Type":"application/json", "Idempotency-Key":str(uuid.uuid4())})
            with HTTP.open(req, timeout=15) as r:
                job = json.load(r)
            key = "/"+job["id"]
            deadline = time.monotonic()+(390 if mode=="council" else 170)
            while job["status"] in ("QUEUED","RUNNING") and time.monotonic()<deadline:
                time.sleep(.35)
                job = get(key)
            history = get(key+"/history")
            actual = ((job.get("report") or {}).get("finding") or {}).get("label")
            report["results"].append(dict(mode=mode, case=index+1, status=job["status"], actual=actual,
                match=actual==row["expected"], ms=job["updated"]-job["created"],history=history, error=job.get("error")))
            partial = [x for x in report["results"] if x["mode"] == mode]
            report["summary"][mode]=dict(total=len(partial), correct=sum(x["match"] for x in partial),
                completed=sum(x["status"]=="SUCCEEDED" for x in partial),
                mean_ms=round(sum(x["ms"] for x in partial)/len(partial)))
            output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf8")
            print(mode,index+1,row["expected"],actual,job["status"],flush=True)
    print(report["summary"])


if __name__=="__main__":
    main()
