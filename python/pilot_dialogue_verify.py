"""Run on a newly created fixed diagnostic job. No third-party services used."""
from pilot_verify import api,out
import json
import pilot
import sys

def record_demo(job_id):
    key="jobs/"+job_id
    job=api(8791,key)
    assert job["mode"]=="pilot" and job["title"]=="动态协作 · 解析器方法改名"
    assert not api(8791,key+"/chat"), "Use a fresh demo"
    history=api(8792,key+"/history")
    assert all(n["id"].startswith("builtin-") for e in history if e["name"]=="recall" for n in json.loads(e["detail"]))
    turns=[]
    for i,question in enumerate(["无法解析的方法叫什么？只回答名称。","它出现在变更前还是变更后？","哪几行证据支持判断？只列编号。","如何修复？用一句话。","上面说的修复要怎么验证？简短回答。"]):
        reply=api(8791+i%2,key+"/chat",dict(question=question,expectedCount=i))
        turns.append(reply)
        print(reply["number"],reply["answer"][:85],reply["sources"][-1],flush=True)
    assert api(8792,key+"/chat")==turns
    assert "较早对话摘要" in turns[-1]["sources"]
    (out/"pilot-dialogue.json").write_text(json.dumps(dict(job=job,history=history,turns=turns),ensure_ascii=False,indent=2),encoding="utf8")


def fallback():
    # An unavailable primary only affects this test process, not the running services.
    backup=pilot.STRONG
    try:
        pilot.STRONG=pilot.Backend("offline","http://127.0.0.1:1","offline")
        res=pilot.opinion(dict(role="analyst",round=1,available=[],knowledge=[],
            observations={"read_log":"L1 | Main.java:4: error: cannot find symbol\nL2 | symbol: method sum()"}))
        assert res["model"]==pilot.CODE.name and res["fallback"]
        print("fallback:",res["model"],res["usage"],flush=True)
        (out/"pilot-fallback.json").write_text(json.dumps(res,ensure_ascii=False,indent=2),encoding="utf8")
    finally:
        pilot.STRONG=backup

if __name__=="__main__":
    fallback()
    if len(sys.argv)>1:
        record_demo(sys.argv[1])
