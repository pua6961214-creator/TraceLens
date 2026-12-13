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
        req=dict(source="def clean():\n    return old()\nprint(clean())",status="runtime_error",expected="test",
                 output='  File "/tmp/main.py", line 2, in clean\nNameError: name \'old\' is not defined')
        with patch.object(pilot,"ready",return_value=True),patch.object(pilot,"completion",
                return_value=(json.dumps(dict(line="3",replacement="print(clean_value())",reason="fix")),{})):
            with self.assertRaises(OSError):
                pilot.patch(req)


    def test_rename_advice_matches_deleted_symbol_and_adjacent_definition(self):
        rows = {"L5": "NameError: name 'parse' is not defined", "D5": "-def parse(x):",
                "D6": "+def extract(x):"}
        req = dict(question="如何修复？用一句话。", finding={"diagnosis": "函数未定义"},
                   evidence=rows, knowledge=[], history=[])
        with patch.object(pilot, "ready", return_value=True), patch.object(pilot, "completion",
                return_value=("将 extract 替换为 parse 并重新导入。", {})):
            reply = pilot.followup(req)
            self.assertTrue(reply["corrected"])
            self.assertIn("从 parse 改为 extract", reply["answer"])
            self.assertNotIn("变更记录", reply["answer"])
            self.assertIn("核对返回值", pilot.followup(dict(req, question="怎么验证？"))["answer"])
        facts = pilot.rename_evidence(rows)
        self.assertEqual(pilot.check_direction("如何修复", "把 parse 改为 extract", facts),
                         "把 parse 改为 extract")
        self.assertIsNone(pilot.rename_evidence(dict(rows, D6="+def extract(y):")))
        self.assertIsNone(pilot.rename_evidence(dict(rows, D5="-def another(x):")))
        self.assertIsNone(pilot.rename_evidence(dict(rows, D6="", D8="+def extract(x):")))


    def test_only_extract_unambiguous_values_from_records(self):
        rows = {"L12": "NameError: name 'old_parser' is not defined", "D1": "@@ parser.py @@",
                "D2": "-def old_parser(s):", "D3": "+def parse(s):"}
        with patch.object(pilot, "route", side_effect=AssertionError):
            req = dict(evidence=rows, finding={"evidence": ["L12", "D2"]})
            self.assertEqual(pilot.followup(dict(req, question="未定义的名称是什么？"))["answer"], "old_parser")
            self.assertEqual(pilot.followup(dict(req, question="哪些证据？只给编号"))["answer"], "L12、D2")
        ambiguous = dict(rows, L13="NameError: name 'second' is not defined")
        self.assertIsNone(pilot.extract_fact("缺失的函数名", {}, ambiguous))
        self.assertIsNone(pilot.extract_fact("如何修复未定义名称？", {}, rows))
        for ref in ["D1", "L81"]:
            answer = pilot.check_direction("如何修复", "改用 parse，依据为 "+ref,
                                           pilot.rename_evidence(rows), rows)
            self.assertNotIn(ref, answer)
            self.assertIn("从 old_parser 改为 parse", answer)
