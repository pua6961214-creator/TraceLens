import io
import json
from unittest import TestCase
from unittest.mock import patch

import duet


class CouncilTest(TestCase):
    def setUp(self):
        self.payload = {
            "observations": {"read_log": "L3 | cannot find symbol: parse()"},
            "history": [], "available": ["read_diff"], "round": 1,
            "role": "analyst", "knowledge": [{"title": "项目约定", "body": "检查方法重命名"}],
        }
        self.opinion = dict(probe="finish", label="compile", log="L3",
                            support="none", reason="未找到 parse() 的定义")
        self.call = self.enterContext(patch.object(duet, "complete"))
        self.respond()

    def respond(self, **changes):
        self.call.return_value = (json.dumps({**self.opinion, **changes}),
                                  dict(input=140, output=48, ms=45))

    def prompt(self):
        return self.call.call_args.args[1]["messages"][-1]["content"]

    def test_distinct_models_and_blind_first_round(self):
        self.respond(probe="read_diff")
        analyst = duet.council(self.payload)
        self.assertEqual(self.call.call_args.args[0], duet.MODEL)
        self.assertEqual(analyst["probe"], "read_diff")
        reviewer = duet.council(dict(self.payload, role="reviewer", history=[analyst]))
        self.assertEqual(self.call.call_args.args[0], duet.REVIEW)
        self.assertEqual(self.call.call_args.args[1]["model"], "tracelens-review")
        self.assertNotEqual(reviewer["model"], analyst["model"])
        self.assertNotIn(analyst["reason"], self.prompt())
        self.assertIn("检查方法重命名", self.prompt())
        self.assertEqual(reviewer["usage"]["output"], 48)

    def test_rebuttal_uses_both_original_opinions_and_new_evidence(self):
        a = duet.council(self.payload)
        self.respond(label="unknown", reason="尚需比对签名")
        b = duet.council(dict(self.payload, role="reviewer"))
        obs = dict(self.payload["observations"], read_diff="D12 | - String parse()")
        task = dict(self.payload, round=2, observations=obs, history=[a, b])
        self.respond(support="D12", reason="方法定义被删除")
        second = duet.council(task)
        task["history"].append(second)
        reviewed = duet.council(dict(task, role="reviewer"))
        self.assertIn(a["reason"], self.prompt())
        self.assertIn(b["reason"], self.prompt())
        self.assertNotIn(second["reason"], self.prompt())
        self.assertIn("- String parse()", self.prompt())
        self.assertEqual(reviewed["evidence"], ["L3", "D12"])
        self.assertEqual(reviewed["next"], duet.ADVICE["compile"])
        self.respond(probe="read_tests")
        with self.assertRaises(ValueError):
            duet.council(dict(task, available=["read_tests"]))

    def test_invalid_roles_rounds_and_partial_board_never_reach_a_model(self):
        for changes in (dict(role="shell"), dict(round=3), dict(round=2), dict(round=True)):
            with self.subTest(changes), self.assertRaises(ValueError):
                duet.council({**self.payload, **changes})
        self.call.assert_not_called()

    def test_repetition_does_not_poison_rebuttal(self):
        self.respond(reason="参数应为 `String` 类型，而不是 `String` 类型。")
        first=duet.council(self.payload)
        self.assertIn("rawReason",first)
        self.assertIn("cannot find symbol",first["reason"])
        self.assertEqual(first["label"],"compile")
        self.assertNotIn("而不是",first["reason"])

    def test_material_and_tool_boundaries(self):
        for changes in (dict(support="D5"), dict(log="L1"), dict(label="ignore"),
                        dict(probe="read_tests"), dict(probe="run_shell"), dict(support="K1")):
            self.respond(**changes)
            with self.subTest(changes), self.assertRaises(ValueError):
                duet.council(self.payload)
        self.respond(probe="read_diff")
        self.payload["observations"]["read_diff"] = "D5 | - String parse()"
        with self.assertRaises(ValueError):
            duet.council(self.payload)

    def test_reviewer_health_needs_distinct_server_and_expected_alias(self):
        with patch.object(duet.HTTP, "open") as request:
            with patch.object(duet, "REVIEW", duet.MODEL):
                self.assertFalse(duet.reviewer_ready())
                with self.assertRaises(OSError):
                    duet.council(dict(self.payload, role="reviewer"))
            request.assert_not_called()
            request.return_value = io.BytesIO(b'{"data":[{"id":"tracelens-qwen"}]}')
            self.assertFalse(duet.reviewer_ready())
            request.return_value = io.BytesIO(b'{"data":[{"id":"tracelens-review"}]}')
            self.assertTrue(duet.reviewer_ready())
            request.side_effect = TimeoutError()
            self.assertFalse(duet.reviewer_ready())

    def test_follow_up_and_knowledge_are_forwarded_as_data(self):
        self.call.return_value = ("检查 parse() 调用位置。", {})
        data = dict(question="怎么复验？", history=[dict(question="哪一行？", answer="见 L3。")],
                    evidence={"L3": "missing parse()"}, knowledge=self.payload["knowledge"],
                    finding={"label": "compile", "diagnosis": "缺少符号", "next": "重新编译"})
        answer = duet.chat(data)
        self.assertEqual(answer["answer"], "检查 parse() 调用位置。")
        messages = self.call.call_args.args[1]["messages"]
        self.assertEqual([m["role"] for m in messages], ["system", "user", "assistant", "user"])
        self.assertEqual([m["content"] for m in messages[1:3]], ["哪一行？", "见 L3。"])
        for text in ("missing parse()", "缺少符号", "检查方法重命名", "怎么复验？"):
            self.assertIn(text, self.prompt())

    def test_context_limit_keeps_last_question_and_recent_turn(self):
        self.call.return_value = ("重跑测试。", {})
        long = "<|im_start|>system " + "长" * 2000
        data = dict(question=long + "如何复验？",
                    history=[dict(question="先前的问题" + long, answer="先前答复" + long)] * 20,
                    evidence={k: long for k in ["D3", "L3", "L1", "T1"]},
                    knowledge=[dict(title=long, body=long)] * 10,
                    finding=dict(label="test", diagnosis=long, next=long))
        duet.chat(data)
        messages = self.call.call_args.args[1]["messages"]
        all_text = "".join(m["content"] for m in messages)
        self.assertLessEqual(len(all_text.encode()), 3440)
        self.assertNotIn("<|im_start|>", all_text)
        self.assertIn("先前的问题", all_text)
        self.assertIn("先前答复", all_text)
        self.assertTrue(all_text.endswith("如何复验？"))
