"""Generate a compact review sheet from a compare.py run; no model requests."""
import argparse
import json
from statistics import mean
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "reports"
parser = argparse.ArgumentParser()
parser.add_argument("report", nargs="?", default="rerun")
args = parser.parse_args()
data = json.loads((ROOT / (args.report + ".json")).read_text(encoding="utf8"))
labels = {"compile":"编译", "jdk":"JDK", "unknown":"待确认", "test":"断言", "dependency":"依赖", None:"失败"}
lines=["# 诊断评测记录", "", "分类命中将预期的“待确认”计为正确。误判只计算给出具体却错误类别的结果。耗时包含排队。", "",
       "| 方式 | 完成 | 分类命中 | 具体误判 | 待确认 | 规则介入 | 平均耗时 |",
       "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
for mode in data["summary"]:
    subset=[r for r in data["results"] if r["mode"]==mode]
    n=len(subset)
    done=sum(r["status"]=="SUCCEEDED" for r in subset)
    correct=sum(r["match"] for r in subset)
    wrong=sum(not r["match"] and r["actual"] not in (None,"unknown") for r in subset)
    abstain=sum(r["actual"]=="unknown" for r in subset)
    guard=sum(any(e["name"]=="guard" for e in r["history"]) for r in subset)
    lines.append(f"| {mode} | {done}/{n} | {correct}/{n} | {wrong} | {abstain} | {guard} | {mean(r['ms'] for r in subset)/1000:.2f} 秒 |")
lines+=["","## 逐例核对","","| 样例 | 方式 | 预期 | 结论 | 角色判断 | 规则介入 |","| --- | --- | --- | --- | --- | --- |"]
for row in data["results"]:
    fixture=data["cases"][row["case"]-1]
    opinions=[labels[json.loads(e["detail"])["label"]] for e in row["history"] if e["name"] in ("analyst","reviewer","opinion")]
    guarded=any(e["name"]=="guard" for e in row["history"])
    lines.append(f"| {fixture['input']['title']} | {row['mode']} | {labels[fixture['expected']]} | {labels[row['actual']]} | {' → '.join(opinions) or '—'} | {'有' if guarded else '无'} |")
(ROOT / (args.report + ".md")).write_text("\n".join(lines)+"\n",encoding="utf8")
print("\n".join(lines[4:6+len(data["summary"])]))
