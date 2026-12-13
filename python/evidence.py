"""Read-only LangChain tools and deterministic evidence checks."""
import re
from langchain.tools import tool

from duet import ADVICE, LABELS

SIGNAL = re.compile(r"error|failure|exception|cannot find|symbol:|not supported|could not|expected|unsupported|incompatible|does not exist|invalid target|^[-+][^-+]|^E\s|^FAILED", re.I)
TEST = re.compile(r"Tests run:.*Failures:\s*[1-9]|Assertion(?:Failed)?Error|^FAILED\s|[1-9]\d* failed\b", re.I)
SYMBOL = re.compile(r"(?:symbol:\s*(?:method|variable|class)\s+|NameError:\s*name\s+['\"])([\w$]+)")
SOURCES = {"read_log": "log", "read_diff": "diff", "read_tests": "tests"}


def window(prefix, text):
    lines = (text or "").splitlines()
    indices = {next((i for i, line in enumerate(lines) if line.strip()), 0)} if lines else set()
    for i, line in enumerate(lines):
        if len(lines) <= 40 or SIGNAL.search(line):
            indices.update(range(max(0, i-1), min(len(lines), i+4)))
            if len(indices) > 60:
                break
    indices.update(range(max(0, len(lines)-5), len(lines)))
    return "\n".join(f"{prefix}{i+1} | {(lines[i][:500].rstrip() or lines[i].lstrip()[:500])}"
                     for i in sorted(indices) if lines[i].strip())


def tools_for(sample):
    @tool
    def read_log() -> str:
        """读取此次构建的日志片段，保留 L 行号。"""
        return window("L", sample["log"])

    @tool
    def read_diff() -> str:
        """读取用户提供的代码变更，保留 D 行号。"""
        return window("D", sample.get("diff"))

    @tool
    def read_tests() -> str:
        """读取用户提供的测试报告，保留 T 行号。"""
        return window("T", sample.get("tests"))

    return {t.name: t for t in (read_log, read_diff, read_tests)
            if (sample.get(SOURCES[t.name]) or "").strip()}


def indexed(obs):
    return {key: value for text in obs.values() for row in text.splitlines()
            for key, sep, value in [row.partition(" | ")] if sep and re.fullmatch(r"[LDT]\d+", key)}


def finding(label, reason, refs):
    return dict(label=label, diagnosis=reason, evidence=list(dict.fromkeys(refs)), next=ADVICE[label])


def valid(result, rows):
    refs = result.get("evidence", [])
    return (result.get("label") in LABELS and bool(result.get("diagnosis", "").strip())
            and bool(result.get("next")) and all(k in rows for k in refs)
            and any(k.startswith("L") for k in refs)
            and (result["label"] != "test" or any(k.startswith("T") for k in refs)))


def baseline(obs, available):
    """Return a tool name when more source material is required, else a finding."""
    rows = indexed(obs)

    def first(kind, pattern):
        regex = re.compile(pattern, re.I)
        return next((k for k, text in rows.items() if k.startswith(kind) and regex.search(text)), None)

    jdk = first("L", r"release version .* not supported|invalid target release|UnsupportedClassVersionError")
    dep = first("L", r"ModuleNotFoundError|ImportError:|No module named|Could not (resolve dependencies|find artifact|transfer artifact|find a version that satisfies)|No matching distribution found")
    test = first("L", TEST.pattern)
    err = first("L", r"cannot find symbol|incompatible types|';' expected|package .* does not exist|SyntaxError|IndentationError|TabError|NameError|AttributeError|TypeError")
    # The earliest specific error wins. Later failures can be downstream effects.
    signal = min((k for k in (jdk, dep, test, err) if k), key=lambda k: int(k[1:]), default=None)
    if signal and signal == jdk:
        return finding("jdk", "目标版本与实际运行或编译环境不兼容。", [jdk])
    if signal and signal == dep:
        return finding("dependency", "依赖无法导入、解析或获取，请检查目标环境及依赖版本。", [dep])
    if signal and signal == test:
        if "read_tests" in available:
            return "read_tests"
        assertion = first("T", r"expected.*(actual|but was)|AssertionError|(?:^|\s)assert\s")
        if assertion:
            return finding("test", "测试断言失败，请对照报告中的输入、预期值与实际结果。", [test, assertion])
        return finding("unknown", "测试阶段失败，缺少足以复核的断言记录。", [test])
    if signal and signal == err:
        if "read_diff" in available:
            return "read_diff"
        refs = [err]
        detail = "源码存在语法、类型或名称解析错误。请核对报错位置。"
        for key, line in rows.items():
            if not key.startswith("L") or not 0 <= int(key[1:]) - int(err[1:]) <= 4:
                continue
            if key != err and re.search(r"(?:Error:|error:)", line):
                break
            match = SYMBOL.search(line)
            if match:
                refs.append(key)
                name = match[1]
                removed = first("D", r"^-(?!-).*?(?<![\w$])" + re.escape(name) + r"(?![\w$])")
                if removed:
                    refs.append(removed)
                    detail = f"无法解析的名称 {name} 出现在删除行中，可能有调用点未同步更新。"
                else:
                    detail = f"无法解析名称 {name}，变更与故障的关系仍需核实。"
                break
        return finding("compile", detail, refs)
    return finding("unknown", "仅凭当前日志无法确定根因，请提供首条异常及相关上下文。", [first("L", r"\S")])


def guard(proposed, check, rows):
    if not valid(check, rows):
        raise ValueError("无效的规则引用")
    if not proposed or not valid(proposed, rows):
        return check
    if check["label"] == "unknown":
        logs = "\n".join(v for k, v in rows.items() if k.startswith("L"))
        if TEST.search(logs) or not re.search(r"error:|exception|failed to|cannot|could not|not found|caused by|fatal", logs, re.I):
            return check
        return proposed
    if check["label"] != proposed["label"] or any(k.startswith("D") for k in check["evidence"]):
        return check
    return {**proposed, "evidence": list(dict.fromkeys(check["evidence"] + proposed["evidence"]))}
