"""Runtime and persistence contracts for the Python repair graph."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import repair


def edit(line, replacement):
    return dict(line=line, replacement=replacement, model="mock", reason="fix")


def result(status, output=""):
    return dict(status=status, output=output, ms=1)


class RepairTests(unittest.TestCase):
    def setUp(self):
        example = Path(__file__).resolve().parents[1] / "examples/repair"
        self.sample = dict(log=(example/"main.py").read_text(encoding="utf8"),
                           tests=(example/"expected.txt").read_text(encoding="utf8").strip())
        self.events = []

    def emit(self, action, detail, checkpoint):
        self.events.append((action, detail, json.loads(json.dumps(checkpoint))))

    def test_two_feedback_rounds(self):
        checks = [result("runtime_error", "NameError"), result("mismatch", "-1"), result("passed", "5")]
        edits = [edit(5, "print(sum_values(2, 3))"), edit(2, "    return a + b")]
        with patch.object(repair, "verify", side_effect=checks) as verify, \
                patch.object(repair.pilot, "patch", side_effect=edits) as propose:
            report = repair.run(self.sample, {}, self.emit)
        self.assertEqual(report["finding"]["label"], "fixed")
        self.assertEqual(report["finding"]["evidence"], ["V0", "V1", "V2"])
        self.assertEqual(propose.call_args_list[0].args[0]["output"], "NameError")
        self.assertEqual(propose.call_args_list[1].args[0]["output"], "-1")
        self.assertIn("sum_values(2, 3)", verify.call_args_list[1].args[0])
        self.assertIn("return a + b", verify.call_args_list[2].args[0])
        self.assertEqual(verify.call_count, 3)

    def test_resume_after_proposal_before_patch_and_after_final_event(self):
        def interrupt(action, detail, checkpoint):
            self.emit(action, detail, checkpoint)
            if action == "route":
                raise InterruptedError()

        with patch.object(repair, "verify", return_value=result("runtime_error")), \
                patch.object(repair.pilot, "patch", return_value=edit(5, "print(sum_values(2, 3))")):
            with self.assertRaises(InterruptedError):
                repair.run(self.sample, {}, interrupt)
        state = self.events[-1][2]
        self.assertEqual(state["phase"], "apply")
        with patch.object(repair, "verify", return_value=result("passed")) as verify, \
                patch.object(repair.pilot, "patch") as propose:
            report = repair.run(self.sample, state, self.emit)
            complete = self.events[-1][2]
            again = repair.run(self.sample, complete, self.emit)
            self.assertEqual(again["finding"], report["finding"])
            verify.assert_called_once()
            propose.assert_not_called()

    def test_rejections_count_against_budget_but_never_run(self):
        edits = [edit(5, "print(5)"), edit(0, "pass"), edit(5, "x = 1\npass")]
        with patch.object(repair, "verify", return_value=result("mismatch")) as verify, \
                patch.object(repair.pilot, "patch", side_effect=edits):
            report = repair.run(self.sample, {}, self.emit)
            self.assertEqual(report["finding"]["label"], "unresolved")
            verify.assert_called_once()
            self.assertEqual(sum(name=="rejected" for name,_,_ in self.events), 3)

    def test_three_valid_edits_are_verified(self):
        edits = [edit(2, f"    return a + {i}") for i in range(3)]
        with patch.object(repair, "verify", return_value=result("mismatch")) as verify, \
                patch.object(repair.pilot, "patch", side_effect=edits):
            report = repair.run(self.sample, {}, self.emit)
            self.assertEqual(report["finding"]["label"], "unresolved")
            self.assertEqual(verify.call_count, 4)

    def test_no_repair_after_success_timeout_or_infrastructure_failure(self):
        with patch.object(repair.pilot, "patch") as propose:
            for status, label in (("passed","fixed"),("timeout","unresolved")):
                with patch.object(repair, "verify", return_value=result(status)):
                    self.assertEqual(repair.run(self.sample, {}, self.emit)["finding"]["label"], label)
            with patch.object(repair, "verify", return_value=result("infra_error")):
                with self.assertRaises(RuntimeError):
                    repair.run(self.sample, {}, self.emit)
            propose.assert_not_called()

    def test_queue_offline_and_result_contract(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(repair, "QUEUE", Path(tmp)):
            self.assertFalse(repair.ready())
            with self.assertRaises(RuntimeError):
                repair.verify("pass", "")
            (Path(tmp)/"worker.heartbeat").touch()
            self.assertTrue(repair.ready())

            def fake_worker(_):
                path, = Path(tmp).glob("*.request.json")
                self.assertEqual(json.loads(path.read_text(encoding="utf8")), {"source":"pass", "expected":""})
                out = path.with_name(path.name.replace("request","result"))
                out.write_text(json.dumps(result("passed")), encoding="utf8")

            with patch.object(repair.time, "sleep", fake_worker):
                self.assertEqual(repair.verify("pass", ""), result("passed"))
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["worker.heartbeat"])
