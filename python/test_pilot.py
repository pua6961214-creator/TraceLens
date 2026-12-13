import json
import unittest
from unittest.mock import patch
import pilot


class PilotTests(unittest.TestCase):
    def test_error_then_fallback(self):
        with patch.object(pilot,"ready",return_value=True), patch.object(pilot,"completion",
                  side_effect=[OSError("offline"),("ok", {"ms":1})]):
            res=pilot.route("analyst",[],None,8,lambda t:dict(answer=t))
            self.assertEqual(res["model"],pilot.CODE.name)
            self.assertTrue(res["fallback"])

    def test_bad_json_falls_back(self):
        with patch.object(pilot,"ready",return_value=True),patch.object(pilot,"completion",
                side_effect=[("not json",{}),('{"x":42}',{})]):
            self.assertEqual(42,pilot.route("analyst",[],{"type":"object"},4,lambda x:x)["x"])

    def test_first_round_blind_and_second_round_pinned(self):
        request=dict(round=1,role="analyst",observations={"read_log":"L2 | error: cannot find symbol\nL5 | method parse(String)"},
                     available=["read_diff"],knowledge=[],brief="previous-vote")
        answer=dict(log="L2",support="none",probe="finish",label="compile",reason="找不到符号")
        with patch.object(pilot,"ready",return_value=True),patch.object(pilot,"completion",return_value=(json.dumps(answer),{})) as call:
            pilot.opinion(request)
            self.assertNotIn("previous-vote",call.call_args.args[1][-1]["content"])
            request["observations"]["read_diff"]="D7 | - parse(String)"
            pilot.opinion(dict(request,round=2,delta=["read_diff"],pins=["L2"]))
            prompt=call.call_args.args[1][-1]["content"]
            self.assertIn("previous-vote",prompt)
            self.assertLess(prompt.index("D7"),prompt.index("L2"))

    def test_context_under_limit(self):
        data=[dict(question=f"round {i} "+"问"*500,answer="答"*700) for i in range(30)]
        self.assertLessEqual(len(pilot.summarize(data).encode()),540)
        with patch.object(pilot,"ready",return_value=True),patch.object(pilot,"completion",return_value=("验证",{})) as call:
            res=pilot.followup(dict(history=data,question="测"*1500+"end",knowledge=[],
                             finding={"diagnosis":"找不到方法"},evidence={"L2":"cannot find", "D1":"- old()", "D2":"+ new()"}))
            self.assertTrue(res["compressed"])
            self.assertLessEqual(res["recent"],3)
            self.assertIn("变更后新增 D2",res["answer"])
            msgs=call.call_args.args[1]
            self.assertTrue(msgs[-1]["content"].endswith("end"))
            self.assertLess(sum(len(m["content"].encode()) for m in msgs),3550)

    def test_patch_line_must_match_failure(self):
        req=dict(source="class Main {\n    return old();\n}",status="compile_error",expected="test",
                 output="Main.java:2: error: cannot find symbol")
        with patch.object(pilot,"ready",return_value=True),patch.object(pilot,"completion",
                return_value=(json.dumps(dict(line="3",replacement="return clean();",reason="fix")),{})):
            with self.assertRaises(OSError):
                pilot.patch(req)
