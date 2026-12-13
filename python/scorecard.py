"""Generate a compact review sheet from a compare.py run; no model requests."""
import argparse
import json
import re
from statistics import mean
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "reports"
LABELS = {"compile": "编译", "jdk": "JDK", "unknown": "待确认", "test": "断言",
          "dependency": "依赖", None: "未完成"}


def guarded(row):
    return any(event["name"] == "guard" for event in row["history"])


def scorecard(data):
    lines = [
        "# TraceLens 诊断评测记录", "",
        "本表统计固定开发样例。预期为“待确认”且返回“待确认”计作命中。"
        "具体误判只计算明确给出错误类别的结果。平均耗时只统计成功任务，包含排队和客户端轮询。"
        "超时表示在统一的轮询期限内未得到结果，服务器可能仍在执行。", "",
        "| 方式 | 完成 | 超时 | 分类命中 | 具体误判 | 待确认 | 规则介入 | 平均耗时 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for mode in data["summary"]:
        subset = [r for r in data["results"] if r["mode"] == mode]
        done = [r for r in subset if r["status"] == "SUCCEEDED"]
        timeout = sum(r["status"] == "TIMEOUT" for r in subset)
        correct = sum(r["match"] for r in done)
        wrong = sum(not r["match"] and r["actual"] not in (None, "unknown") for r in done)
        abstain = sum(r["actual"] == "unknown" for r in done)
        elapsed = f"{mean(r['ms'] for r in done)/1000:.2f} 秒" if done else "—"
        lines.append(f"| {mode} | {len(done)}/{len(subset)} | {timeout} | {correct}/{len(subset)} | "
                     f"{wrong} | {abstain} | {sum(map(guarded, subset))} | {elapsed} |")
    lines += ["", "## 逐例核对", "", "| 样例 | 方式 | 预期 | 结论 | 角色判断 | 规则介入 |",
              "| --- | --- | --- | --- | --- | --- |"]
    for row in data["results"]:
        fixture = data["cases"][row["case"] - 1]
        opinions = [LABELS.get(json.loads(e["detail"])["label"], "其他") for e in row["history"]
                    if e["name"] in ("analyst", "reviewer", "opinion", "plan")]
        verdict = LABELS.get(row["actual"], "其他") if row["status"] == "SUCCEEDED" else row["status"]
        lines.append(f"| {fixture['input']['title']} | {row['mode']} | {LABELS[fixture['expected']]} | "
                     f"{verdict} | {' → '.join(opinions) or '—'} | {'有' if guarded(row) else '无'} |")
    return lines


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("report", nargs="?", default="rerun")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", args.report):
        parser.error("Invalid report name")
    data = json.loads((ROOT / (args.report + ".json")).read_text(encoding="utf8"))
    lines = scorecard(data)
    (ROOT / (args.report + ".md")).write_text("\n".join(lines) + "\n", encoding="utf8")
    print("\n".join(lines[4:6+len(data["summary"])]))


if __name__ == "__main__":
    main()
