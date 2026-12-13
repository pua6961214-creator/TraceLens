"""Reproducible local HTTP verification. Only submits the fixed programs below."""
import json
import time
from pathlib import Path
import urllib.request
import sys

out = Path(__file__).resolve().parents[1]/"reports"
http = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def api(port,path,data=None):
    assert port in (8787,8791,8792)
    url="http://127.0.0.1:"+str(port)+"/api/"+path
    req=urllib.request.Request(url,headers={"Content-Type":"application/json"},data=json.dumps(data).encode() if data else None)
    with http.open(req,timeout=180) as res:
        return json.load(res)


def wait(mode,sample):
    result=api(8791,"jobs?mode="+mode,sample)
    key="jobs/"+result["id"]
    print(key,flush=True)
    until=time.monotonic()+650
    while result["status"] in ("RUNNING","QUEUED") and time.monotonic()<until:
        time.sleep(.75)
        result=api(8792,key)
    events=api(8792,key+"/history")
    assert result["status"]=="SUCCEEDED",result.get("error")
    return result,events


def repair(case,program,expected):
    job,events=wait("repair",dict(title=case,log=program,diff="",tests=expected))
    checks=[json.loads(e["detail"]) for e in events if e["name"]=="sandbox"]
    print(case, [s["status"] for s in checks], job["report"]["finding"]["label"],flush=True)
    return dict(job=job,history=events,checks=checks)


if __name__=="__main__":
    original="""public class Main {
    static int sum(int a, int b) {
        return a - b;
    }
    public static void main(String[] args) {
        System.out.println(sum(2, 3));
    }
}"""
    if "retry" in sys.argv:
        data=repair("两阶段修复 · 缺失方法和计算错误",original.replace("println(sum(","println(oldSum("),"5")
        target="pilot-retry"
    elif "pass" in sys.argv:
        data=repair("正确程序 · 无需改动",original.replace("a - b","a + b"),"5")
        target="pilot-clean"
        assert len(data["checks"])==1 and not any(x["name"]=="patch" for x in data["history"])
    else:
        data=repair("断言验证 · 两数之和",original,"5")
        target="pilot-assertion"
    (out/(target+".json")).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf8")
    assert data["checks"][-1]["status"]=="passed"
