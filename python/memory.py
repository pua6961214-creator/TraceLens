"""Job-scoped chat, explicit troubleshooting notes and local hybrid retrieval."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import struct
import time
import unicodedata
import urllib.request
from http.client import HTTPException

from langchain_core.embeddings import Embeddings

import pilot
from store import Store, StoreError


# An error signature is a stronger signal than sharing words such as "find".
_CARDS = {
    "compile": (
        "编译失败与未定义符号",
        "出现 cannot find symbol 或 NameError 时，核对报错文件和缺失的名称，再对照 Git diff "
        "检查改名、签名和导入。若声明已改名，搜索旧调用点，修改后重新运行受影响的模块。",
        r"cannot find symbol|cannot resolve symbol|改名|找不到符号|无法解析的符号|nameerror|未定义",
    ),
    "jdk": (
        "JDK 与编译目标版本",
        "遇到 invalid target release 或 release version not supported，核对 CI 工具链、"
        "编译器与项目目标版本。出现 UnsupportedClassVersionError 时检查加载字节码的运行时。",
        r"invalid target release|release version|unsupportedclassversionerror|jdk|工具链|字节码",
    ),
    "dependency": (
        "构建依赖解析失败",
        "Could not find artifact 时先核对 Maven 仓库、制品坐标和版本。Could not transfer artifact "
        "还需检查网络、权限和镜像。若 pip 报 No matching distribution，核对解释器版本和索引源。",
        r"maven|artifact|dependencies|gradle|no matching distribution|依赖|仓库|镜像",
    ),
    "test": (
        "测试断言失败",
        "在 pytest 等测试报告中定位首个 AssertionError，对照 expected、actual 和业务约定。"
        "固定输入与运行环境，单独重跑失败用例，检查是否依赖其他测试的状态。",
        r"assertion|pytest|tests run|expected.*(?:actual|but was)|断言|测试失败",
    ),
    "python": (
        "Python 模块导入失败",
        "遇到 ModuleNotFoundError 或 ImportError，核对 Python 解释器、安装环境、模块名、包名和依赖锁文件。"
        "用同一个解释器复现导入，再运行原测试。",
        r"modulenotfounderror|no module named|importerror|模块导入",
    ),
    "syntax": (
        "Python 语法与缩进错误",
        "遇到 SyntaxError 或 IndentationError，查看报错行和上一行的冒号、括号与缩进，"
        "再用相同版本的 Python 对源码执行语法检查。",
        r"syntaxerror|indentationerror|taberror|语法|缩进",
    ),
    "unknown": (
        "退出码与缺失证据",
        "仅有 BUILD FAILURE 或 exit code 1 时先保留待确认状态。请补充失败阶段、首条具体异常、"
        "异常前后日志和测试报告，分享之前移除密钥。",
        r"exit code|exited with code|退出码|证据不足|缺少证据",
    ),
}
BUILTINS = {
    "builtin-" + name: dict(id="builtin-" + name, title=title, body=body,
                            jobId="", builtin=True, time=0)
    for name, (title, body, _) in _CARDS.items()
}
SIGNALS = {"builtin-" + name: re.compile(card[2]) for name, card in _CARDS.items()}
ALIASES = {
    "compile": ("编译失败", "compiler", "javac", "找不到符号", "cannot find symbol", "nameerror"),
    "jdk": ("invalid target release", "unsupportedclassversionerror", "release version"),
    "dependency": ("依赖", "dependencies", "resolve artifact", "find artifact", "transfer artifact"),
    "test": ("tests", "assertionerror", "assertionfailederror", "断言", "测试失败", "pytest"),
    "python": ("modulenotfounderror", "no module named", "importerror"),
    "syntax": ("syntaxerror", "indentationerror", "taberror", "语法", "缩进"),
    "unknown": ("exit code", "退出码", "待确认", "证据不足"),
}
IGNORE = set(
    "a an the with to is in for of and at on error failed 构建 日志 失败 问题 检查 如何 什么 这个 需要 错误 建议 查看".split()
)
WORDS = re.compile(r"[a-z0-9_$]+|[\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U000323af]+")


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).lower()


def guide(text: str) -> str:
    """Deterministic guide, independent of the embedding and chat services."""
    text = normalize(text)
    for name, signals in (
        ("python", ("modulenotfounderror", "no module named", "importerror")),
        ("syntax", ("syntaxerror", "indentationerror", "taberror")),
        ("test", ("assertionerror", "assertionfailederror", "failures:", "expected:", "but was")),
        ("jdk", ("invalid target release", "release version", "unsupportedclassversionerror")),
        ("dependency", ("could not resolve dependencies", "transfer artifact", "find artifact",
                        "no matching distribution", "could not find a version")),
        ("compile", ("cannot find symbol", "symbol:", "nameerror")),
    ):
        if any(signal in text for signal in signals):
            return _CARDS[name][1]
    if any(signal in text for signal in ("incompatible types", "';' expected", "does not exist")):
        return "从第一条编译器错误开始，检查变量类型、语法与包名。"
    return "没有匹配的排障条目，请补充第一个具体异常及其上下文。"


def tokens(text: str) -> set[str]:
    terms = set()
    for word in WORDS.findall(text):
        if not word.isascii():
            terms.update(word[i:i+2] for i in range(len(word) - 1))
        elif len(word) > 1 and not word[0].isdigit():
            terms.add(word)
    terms.update(key for key, aliases in ALIASES.items() if any(alias in text for alias in aliases))
    return terms - IGNORE


def _score(note: dict, phrase: str, terms: set[str]) -> int:
    if not phrase:
        return 1
    title, body = normalize(note["title"]), normalize(note["body"])
    exact = 22 if phrase in title else 12 if phrase in body else 0
    title_hits = tokens(title) & terms
    body_hits = tokens(body) & (terms - title_hits)
    return exact + 4 * len(title_hits) + 2 * len(body_hits)


def _clip(text: str, limit: int) -> str:
    return text.replace("<|", "＜|").strip()[:limit]


VECTOR = struct.Struct("<1024f")
NETWORK_ERRORS = (OSError, HTTPException, ValueError, TypeError, KeyError, OverflowError)


def _unit(vector) -> list[float]:
    if not isinstance(vector, (list, tuple)) or len(vector) != 1024:
        raise ValueError("Invalid embedding dimension")
    norm = math.hypot(*vector)
    if not math.isfinite(norm) or norm <= 0:
        raise ValueError("Invalid embedding norm")
    return [n / norm for n in vector]


class LocalEmbeddings(Embeddings):
    """LangChain embeddings adapter. One adapter per retrieval shares an 8s budget."""

    instruction = "Instruct: Given a software failure, retrieve relevant troubleshooting notes.\nQuery: "
    model = "tracelens-embed"
    version = "Qwen3-Embedding-0.6B-Q8_0/06507c7b/v1"

    def __init__(self, endpoint: str):
        self.endpoint = endpoint
        self.deadline = time.monotonic() + 8
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def ready(self) -> bool:
        if not self.endpoint:
            return False
        try:
            with self.http.open(self.endpoint + "/v1/models", timeout=.75) as response:
                return any(row["id"] == self.model for row in json.load(response)["data"])
        except NETWORK_ERRORS:
            return False

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Retrieval budget exhausted")
        request = urllib.request.Request(
            self.endpoint + "/v1/embeddings",
            data=json.dumps(dict(model=self.model, input=texts, encoding_format="float")).encode(),
            headers={"Content-Type": "application/json"},
        )
        with self.http.open(request, timeout=remaining) as response:
            data = json.load(response)["data"]
        if not isinstance(data, list) or len(data) != len(texts):
            raise ValueError("Incomplete vectors")
        indexed = {}
        for row in data:
            i = row["index"]
            if type(i) is not int or i not in range(len(texts)) or i in indexed:
                raise ValueError("Invalid embedding index")
            indexed[i] = _unit(row["embedding"])
        if time.monotonic() > self.deadline:
            raise TimeoutError("Retrieval budget exhausted")
        return [indexed[i] for i in range(len(texts))]

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([self.instruction + _clip(text, 220)])[0]


def _cosine(a, b) -> float:
    return min(1.0, max(-1.0, sum(x*y for x, y in zip(a, b))))


class Memory:
    def __init__(self, store: Store, endpoint: str | None = None):
        self.store = store
        if endpoint is None:
            endpoint = os.getenv("TL_EMBED_URL", "http://127.0.0.1:18790")
        self.endpoint = endpoint.strip().rstrip("/")

    def vector_ready(self) -> bool:
        return LocalEmbeddings(self.endpoint).ready()

    def save(self, title: str, body: str, job_id: str | None = None) -> dict:
        return self.store.save_note(title, body, job_id)

    def delete(self, note_id: str):
        self.store.delete_note(note_id)

    def _rank(self, phrase: str, limit: int):
        if not 1 <= limit <= 100:
            raise StoreError(400, "检索数量必须在 1 到 100 之间")
        notes = self.store.notes() + [note.copy() for note in BUILTINS.values()]
        terms = tokens(phrase)
        return sorted(
            ((_score(note, phrase, terms), note) for note in notes),
            key=lambda hit: (-hit[0], hit[1]["builtin"], -hit[1]["time"], hit[1]["id"]),
        )

    def search(self, q: str = "", limit: int = 100) -> list[dict]:
        hits = self._rank(normalize((q or "").strip()), limit)
        return [note for score, note in hits if score > 0][:limit]

    def _similarities(self, query: str, notes: list[dict]) -> dict[str, float]:
        if not self.endpoint:
            return {}
        engine = LocalEmbeddings(self.endpoint)
        try:
            query_vector = engine.embed_query(query)
            cached = self.store.vectors()
            missing, scores = [], {}
            for note in notes:
                key = note["id"]
                document = _clip(note["title"] + "\n" + note["body"], 240)
                digest = hashlib.sha256((engine.version + "\n" + document).encode()).hexdigest()
                row = cached.get(key)
                if row and row[0] == digest:
                    try:
                        scores[key] = _cosine(query_vector, _unit(VECTOR.unpack(row[1])))
                        continue
                    except (struct.error, ValueError):
                        pass  # A damaged cached row can be rebuilt, like an outdated one.
                if len(missing) < 12:
                    missing.append((key, digest, document))
            # No database transaction spans an HTTP call. Query vectors are never cached.
            for start in range(0, len(missing), 4):
                batch = missing[start:start+4]
                vectors = engine.embed_documents([item[2] for item in batch])
                rows = []
                for (key, digest, _), vector in zip(batch, vectors, strict=True):
                    rows.append((key, digest, VECTOR.pack(*vector)))
                    scores[key] = _cosine(query_vector, vector)
                self.store.put_vectors(rows)
            return scores
        except NETWORK_ERRORS:
            # Never log user notes, queries or model responses on the fallback path.
            return {}

    def retrieve(self, q: str, limit: int = 12) -> list[dict]:
        phrase = normalize((q or "").strip())
        if not phrase:
            return []
        hits = self._rank(phrase, limit)
        similarities = self._similarities(q, [note for _, note in hits])
        depth = max(12, 3 * limit)
        lexical = [note["id"] for points, note in hits if points > 0][:depth]
        dense = sorted((k for k, v in similarities.items() if v >= .49),
                       key=similarities.get, reverse=True)[:depth]
        candidates = set(lexical + dense)
        results = []
        for points, note in hits:
            key = note["id"]
            if key not in candidates:
                continue
            exact = note["builtin"] and bool(SIGNALS[key].search(phrase))
            has_terms = points > 0 and (exact if note["builtin"] else points >= 4)
            cosine = similarities.get(key, 0.0)
            if not has_terms and cosine < .49:
                continue
            lex = points / (points + 8)
            semantic = min(1.0, max(0.0, (cosine - .28) / .48))
            hybrid = key in similarities
            base = (lex + semantic) / 2 if hybrid else lex
            rank = base + .1 * exact + .1 * (phrase in normalize(note["title"]))
            results.append(dict(note=note, source="hybrid" if hybrid else "lexical",
                                score=round(rank / 1.2, 4), lexical=round(lex, 4),
                                cosine=round(cosine, 4)))
        results.sort(key=lambda m: (-m["score"], m["note"]["builtin"],
                                    -m["note"]["time"], m["note"]["id"]))
        return results[:limit]

    def recall(self, q: str) -> list[dict]:
        """A narrower prompt filter prevents adjacent topics from becoming evidence."""
        phrase = normalize(q)
        identified = any(signal.search(phrase) for signal in SIGNALS.values())
        snippets = []
        for match in self.retrieve(q):
            note = match["note"]
            if note["builtin"] and not SIGNALS[note["id"]].search(phrase):
                if identified or match["cosine"] < .60:
                    continue
            snippets.append(dict(id=note["id"], title=note["title"], body=note["body"][:360],
                                 source=match["source"], score=match["score"],
                                 lexical=match["lexical"], cosine=match["cosine"]))
            if len(snippets) == 3:
                break
        return snippets

    def _adjacent(self, job_id: str, evidence: dict) -> dict:
        cited = dict(evidence)
        wanted = {f"D{int(ref[1:]) + step}" for ref in evidence if re.fullmatch(r"D\d+", ref)
                  for step in (-1, 1)}
        if wanted:
            for event in self.store.events(job_id):
                if event["name"] == "read_diff":
                    for line in event["detail"].splitlines():
                        ref, separator, text = line.partition(" | ")
                        if separator and ref in wanted:
                            cited.setdefault(ref, text)
        return cited

    def ask(self, job_id: str, question: str, expected_count: int) -> dict:
        if not isinstance(question, str) or not question.strip() or len(question) > 2000:
            raise StoreError(400, "问题不能为空且最多 2000 字")
        question = question.strip()
        if type(expected_count) is not int or not 0 <= expected_count < 2**31 - 1:
            raise StoreError(400, "对话版本无效")
        job = self.store.get(job_id)
        if job["status"] != "SUCCEEDED" or not job.get("report") or job["mode"] == "repair":
            raise StoreError(409, "仅支持追问已完成的诊断")
        history = self.store.turns(job_id)
        if (history[-1]["number"] if history else 0) != expected_count:
            raise StoreError(409, "对话已更新，请刷新")
        report = job["report"]
        cited = self._adjacent(job_id, report["evidence"])
        notes = self.recall(" ".join([question, job["title"], *report["evidence"].values()]))
        request = dict(
            question=question, finding=report["finding"], evidence=cited, knowledge=notes,
            history=[dict(question=t["question"], answer=t["answer"]) for t in history],
        )
        try:
            reply = pilot.followup(request)
        except NETWORK_ERRORS as exc:
            raise StoreError(503, "对话模型暂不可用，请稍后重试") from exc
        sources = list(cited)[:12] + ["知识 · " + n["title"] for n in notes]
        sources.append(reply["model"] + ("（备用）" if reply.get("fallback") else ""))
        if reply.get("corrected"):
            sources.append("函数改名证据校正")
        if reply.get("compressed"):
            sources.append("较早对话摘要")
        # Store checks the same version inside its transaction after inference.
        return self.store.append_turn(job_id, question, reply["answer"], sources, expected_count)
