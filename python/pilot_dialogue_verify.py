"""Exercise five follow-ups against a new, fixed Python diagnosis on local nodes."""
import argparse
import json
import urllib.parse

import pilot
from pilot_verify import DEFAULT_PORT, api, save_report, wait


def record_demo(port, peer):
    sample = dict(
        title="Python 解析器改名",
        log="Traceback (most recent call last):\n  File \"parser.py\", line 7, in build\n"
            "    return normalize(title)\nNameError: name 'normalize' is not defined",
        diff="@@ parser.py @@\n-def normalize(s):\n+def clean(s):", tests="",
    )
    notes = api(port, "notes?" + urllib.parse.urlencode({"q": ""}))
    if any(not n["builtin"] for n in notes):
        raise RuntimeError("Use a dedicated test workspace with no personal notes")
    job, history = wait("pilot", sample, port, peer)
    key = "jobs/" + job["id"]
    if any(not n["id"].startswith("builtin-") for e in history if e["name"] == "recall"
           for n in json.loads(e["detail"])):
        raise RuntimeError("Demo must use built-in notes only")
    if api(port, key + "/chat"):
        raise RuntimeError("Expected a new job")
    turns = []
    questions = [
        "缺失的函数叫什么？只回答名称。",
        "它出现在变更前还是变更后？",
        "哪几行证据支持判断？只列编号。",
        "如何修复？用一句话。",
        "上面说的修改要怎么验证？简短回答。",
    ]
    for i, question in enumerate(questions):
        response = api((port, peer)[i % 2], key + "/chat", dict(question=question, expectedCount=i))
        turns.append(response)
        print(response["number"], response["answer"][:85], flush=True)
    if api(peer, key + "/chat") != turns or api(port, key + "/chat") != turns:
        raise RuntimeError("Chat history mismatch")
    if "较早对话摘要" not in turns[-1]["sources"]:
        raise RuntimeError("Missing older-turn summary")
    if turns[0]["answer"].strip() != "normalize":
        raise RuntimeError("Incorrect missing symbol")
    if set(turns[2]["answer"].split("、")) != set(job["report"]["finding"]["evidence"]):
        raise RuntimeError("Follow-up cited different evidence than the recorded diagnosis")
    if "clean" not in turns[3]["answer"]:
        raise RuntimeError("Missing replacement name")
    save_report("pilot-dialogue", dict(job=job, history=history, turns=turns))


def fallback():
    # Only this process sees the unavailable first endpoint.
    backup = pilot.STRONG
    try:
        pilot.STRONG = pilot.Backend("offline", "http://127.0.0.1:1", "offline")
        res = pilot.opinion(dict(role="analyst", round=1, available=[], knowledge=[],
                                 observations={"read_log": "L1 | SyntaxError: expected ':'"}))
        if not res["fallback"] or res["model"] not in {pilot.CODE.name, pilot.SMALL.name}:
            raise RuntimeError("Expected a backup route")
        print("Fallback", res["model"], res["usage"], flush=True)
        save_report("pilot-fallback", res)
    finally:
        pilot.STRONG = backup


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--peer-port", type=int, help="Optional second instance sharing the same database")
    parser.add_argument("--fallback-only", action="store_true", help="Only verify local model failover")
    args = parser.parse_args()
    if args.fallback_only:
        fallback()
    else:
        record_demo(args.port, args.peer_port or args.port)
