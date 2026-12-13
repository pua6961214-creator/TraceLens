"""Run the actual graph with local deterministic model responses."""
from http.client import IncompleteRead
import json
from unittest.mock import Mock, patch

import pytest

import diagnosis
import duet
import evidence
import pilot

RENAME = {"title": "rename", "log": "Traceback\nNameError: name 'old' is not defined",
          "diff": "-def old():\n+def new():", "tests": ""}


def rules(log):
    return diagnosis.run(dict(RENAME, log=log), "rules", None, None, lambda *_: None)["finding"]


def test_first_error_before_follow_on_failure():
    result = rules(RENAME["log"] + "\nModuleNotFoundError: No module named 'other'")
    assert result["label"] == "compile" and result["evidence"] == ["L2", "D1"]
    assert rules("ModuleNotFoundError: missing\n" + RENAME["log"])["label"] == "dependency"
    assert rules("SyntaxError: ':' expected\n" + RENAME["log"])["evidence"] == ["L1"]


def test_empty_lines_are_not_references():
    logs = "\n" * 90 + "  " * 400 + "no details\n" + "\n" * 80
    assert rules(logs)["evidence"] == ["L91"]
    snippet = evidence.tools_for({"log": logs})["read_log"].invoke({})
    assert duet.select_lines({"read_log": snippet}) == {"L91": "no details"}


def test_probe_can_tolerate_truncated_reply():
    for module, probe in ((pilot, lambda: pilot.ready(pilot.CODE)), (duet, duet.reviewer_ready)):
        with patch.object(module.HTTP, "open", side_effect=IncompleteRead(b"[")):
            assert not probe()


def test_graph_uses_distinct_reviewer_when_primary_inference_fails():
    called = []
    def complete(backend, messages, schema, limit):
        called.append(backend.name)
        if backend == pilot.STRONG:
            raise OSError("unavailable")
        probe = "read_diff" if len(called) <= 3 else "finish"
        data = dict(log="L2", support="none", probe=probe, label="compile", reason="调用名称缺失")
        return json.dumps(data), {}

    events = []
    with patch.object(pilot, "ready", return_value=True), patch.object(pilot, "completion", complete):
        report = diagnosis.run(RENAME, "pilot", None, Mock(recall=lambda _: []),
                               lambda n,d,s: events.append((n,d)))
    assert called == [pilot.STRONG.name, pilot.CODE.name, pilot.SMALL.name] * 2
    assert ("consensus", "agreed") in events
    assert report["finding"]["evidence"] == ["L2", "D1"]


def test_rebuild_resumes_after_first_opinion_without_replaying_it():
    events, states, calls = [], [], []
    def vote(req):
        calls.append((req["role"], req["round"]))
        if req["role"] == "reviewer":
            assert req["analyst_model"] == "one"
            assert all(v["round"] < req["round"] for v in req["history"])
        return dict(role=req["role"], round=req["round"], label="compile", model="one",
                    evidence=["L2"], reason="missing", probe="finish")

    def save(n, d, s):
        events.append(n)
        states.append(json.loads(json.dumps(s)))
        if len(calls) == 1 and n == "opinion":
            raise InterruptedError()

    knowledge = Mock(recall=Mock(return_value=[]))
    with patch.object(pilot, "opinion", vote):
        with pytest.raises(InterruptedError):
            diagnosis.run(RENAME, "pilot", None, knowledge, save)
        assert states[-1]["phase"] == "route"
        resumed = diagnosis.run(RENAME, "pilot", states[-1], knowledge, save)
    assert events.count("read_log") == events.count("read_diff") == 1
    assert calls.count(("analyst", 1)) == 1
    assert states[-1]["board"]["state"] == "insufficient"
    assert len(calls) <= 8 and states[-1]["phase"] == "complete"
    again = diagnosis.run(RENAME, "pilot", states[-1], knowledge, Mock(side_effect=AssertionError))
    assert resumed["finding"] == again["finding"]
    knowledge.recall.assert_called_once()


def test_guard_rejects_invented_reference_and_unverified_test():
    rows = {"L1": "Tests run: 8, Failures: 1"}
    check = evidence.baseline({"read_log": "L1 | " + rows["L1"]}, [])
    for label, refs in [("compile", ["L999"]), ("test", ["L1"])]:
        assert evidence.guard(evidence.finding(label, "unproven", refs), check, rows) == check
    assert check["label"] == "unknown"
