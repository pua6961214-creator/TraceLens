"""Bounded LangGraph Python repair workflow. Only the Docker broker runs source."""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from typing import TypedDict
import uuid

from langgraph.graph import END, START, StateGraph

import pilot
from sandbox_worker import DEFAULT_QUEUE, atomic, prepare, safe_file

QUEUE = DEFAULT_QUEUE
MAX_EDITS = 3
RESULTS = {"passed", "mismatch", "compile_error", "runtime_error", "timeout", "infra_error"}


def ready() -> bool:
    beat = QUEUE / "worker.heartbeat"
    try:
        return (os.access(QUEUE, os.W_OK) and safe_file(beat)
                and abs(time.time() - beat.stat().st_mtime) < 30)
    except OSError:
        return False


def verify(source: str, expected: str) -> dict:
    """Send data to a dedicated worker. Never fall back to local execution."""
    if not ready():
        raise RuntimeError("Docker 验证进程离线，请先启动 Python 沙箱验证器。")
    prepare(QUEUE)
    token = str(uuid.uuid4())
    req = QUEUE / f"{token}.request.json"
    out = QUEUE / f"{token}.result.json"
    try:
        payload = json.dumps({"source": source, "expected": expected}, ensure_ascii=False)
        atomic(req, payload.encode("utf8"))
        deadline = time.monotonic() + 65
        while time.monotonic() < deadline:
            if safe_file(out):
                with out.open("rb") as stream:
                    data = stream.read(60001)
                if len(data) > 60000:
                    raise RuntimeError("隔离验证结果超出上限。")
                result = json.loads(data)
                if (not isinstance(result, dict) or result.get("status") not in RESULTS
                        or not isinstance(result.get("output"), str)
                        or type(result.get("ms")) is not int):
                    raise RuntimeError("隔离验证返回的结果格式无效。")
                return result
            time.sleep(.16)
        raise RuntimeError("未能及时收到隔离验证结果。")
    finally:
        for path in (req, out):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class RepairState(TypedDict):
    source: str
    expected: str
    checks: list[dict]
    tried: list[str]
    tries: int
    version: int
    prior: str
    edit: dict
    phase: str
    stop: str


def apply_edit(state: RepairState) -> dict:
    edit = state["edit"]
    lines = state["source"].split("\n")
    index, after = edit.get("line"), edit.get("replacement")
    if (type(index) is not int or not 1 <= index <= len(lines) or not isinstance(after, str)
            or not after.strip() or len(after) > 640 or len(after.splitlines()) != 1
            or "\n" in after or "\r" in after):
        raise ValueError("补丁必须替换现有的一行，最长为 640 个字符。")
    before = lines[index-1]
    if after.rstrip() == before.rstrip():
        raise ValueError("补丁没有改变代码。")
    # Reject obvious shortcuts. This is not a substitute for sandboxing or additional tests.
    printed = re.fullmatch(r"print\s*\(\s*(.*?)\s*\)\s*;?", after.strip())
    if printed and printed[1].strip("'\"") == state["expected"].strip():
        raise ValueError("拒绝直接打印预期值，请修正计算逻辑。")
    if re.search(r"\b(?:exit|quit|exec|eval)\s*\(", after):
        raise ValueError("补丁不得提前退出或执行动态代码。")
    lines[index-1] = after
    source = "\n".join(lines)
    if len(source) > 16000:
        raise ValueError("补丁超过源码大小限制。")
    if _digest(source) in state["tried"]:
        raise ValueError("该源码版本已经验证过。")
    return dict(attempt=state["version"] + 1, model=edit["model"], reason=edit["reason"],
                before=before, after=after, line=index, source=source)


def build_graph(emit):
    """Persist the next node with its event so a new worker can resume mid-loop."""
    def record(state, name, detail, **updates):
        updated = {**state, **updates}
        emit(name, detail, updated)
        return updated

    def plan(state):
        version = state["version"]
        text = f"在新容器中复验第 {version} 版补丁" if version else "在隔离容器中检查 main.py 的语法与输出"
        return record(state, "strategy", text, phase="check")

    def check(state):
        result = verify(state["source"], state["expected"])
        if result["status"] == "infra_error":
            raise RuntimeError("Docker 未能验证程序，请检查验证进程与镜像。")
        item = dict(attempt=state["version"], status=result["status"], output=result["output"],
                    ms=result["ms"], expected=state["expected"])
        stop = ""
        if item["status"] == "passed":
            stop = ("补丁通过语法检查，运行结果与预期一致。" if state["version"]
                    else "原始程序已通过本次断言，无需修改。")
        elif item["status"] == "timeout":
            stop = "执行超时，停止自动修复。"
        elif state["tries"] >= MAX_EDITS:
            stop = "三次修复机会已用尽，本次断言仍未通过。"
        return record(state, "sandbox", item, checks=state["checks"] + [item], stop=stop,
                      phase="finish" if stop else "propose")

    def propose(state):
        last = state["checks"][-1]
        request = dict(source=state["source"], expected=state["expected"], prior=state["prior"],
                       output=last["output"], status=last["status"])
        try:
            edit = pilot.patch(request)
        except (OSError, ValueError):
            text = "模型暂不可用或未给出有效单行补丁，保留上次验证结果。"
            return record(state, "rejected", text, phase="finish", stop=text)
        route = "生成补丁 · " + edit["model"] + (" · 备用模型" if edit.get("fallback") else "")
        return record(state, "route", route, tries=state["tries"]+1, phase="apply", edit=edit)

    def apply(state):
        try:
            patch = apply_edit(state)
        except ValueError as exc:
            stop = "三次修复机会已用尽，请人工复核。" if state["tries"] >= MAX_EDITS else ""
            return record(state, "rejected", str(exc), prior=str(exc), stop=stop, edit={},
                          phase="finish" if stop else "propose")
        return record(state, "patch", patch, version=patch["attempt"], source=patch["source"],
                      tried=state["tried"] + [_digest(patch["source"])], edit={},
                      prior=patch["before"] + " → " + patch["after"], phase="plan")

    def finish(state):
        return record(state, "strategy", state["stop"], phase="complete")

    graph = StateGraph(RepairState)
    nodes = {"plan": plan, "check": check, "propose": propose, "apply": apply, "finish": finish}
    for name, action in nodes.items():
        graph.add_node(name, action)
    graph.add_conditional_edges(START, lambda state: state["phase"],
                                {**{k: k for k in nodes}, "complete": END})
    graph.add_edge("plan", "check")
    for name, targets in (("check", ("propose", "finish")), ("propose", ("apply", "finish")),
                          ("apply", ("plan", "propose", "finish"))):
        graph.add_conditional_edges(name, lambda state: state["phase"], {k:k for k in targets})
    graph.add_edge("finish", END)
    return graph.compile()


def run(sample: dict, checkpoint: dict, emit) -> dict:
    started = time.monotonic()
    source = sample["log"].replace("\r\n", "\n").replace("\r", "\n")
    expected = sample["tests"]
    if (not source.strip() or len(source)>16000 or not isinstance(expected, str)
            or len(expected)>2000 or (sample.get("diff") or "").strip()):
        raise ValueError("请提交单文件 Python 源码与预期标准输出。")
    initial = checkpoint or RepairState(source=source, expected=expected, checks=[], tried=[_digest(source)],
                                        tries=0, version=0, prior="", edit={}, phase="plan", stop="")
    state = build_graph(emit).invoke(initial, config={"recursion_limit": 18})
    passed = state["checks"][-1]["status"] == "passed"
    evidence = {f"V{c['attempt']}": f"{c['status']} · {c['output']}" for c in state["checks"]}
    finding = dict(label="fixed" if passed else "unresolved", diagnosis=state["stop"], evidence=list(evidence),
                   next="复核修改并补充边界测试。" if passed else "核对实际错误信息、输入与预期输出。")
    return dict(finding=finding, evidence=evidence, guide="每个版本单独运行，仅检查本次输出断言。",
                review=None, millis=round((time.monotonic()-started)*1000))
