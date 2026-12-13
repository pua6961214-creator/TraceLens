"""Fast offline worker tests. Set TL_RUN_SANDBOX_TESTS=1 for real, disposable containers."""
from pathlib import Path
import json
import os
import tempfile
import unittest
from unittest.mock import patch
import uuid

import sandbox_worker as worker


class BrokerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="tl-沙箱-")
        self.addCleanup(self.temp.cleanup)
        self.q = Path(self.temp.name)
        worker.prepare(self.q)
        job = str(uuid.uuid4())
        self.request = self.q / f"{job}.request.json"
        self.response = self.q / f"{job}.result.json"

    def test_isolation_flags_and_no_mounts(self):
        args = worker.command("tl-check-test")
        self.assertIn("--network=none", args)
        self.assertIn("--cap-drop=ALL", args)
        self.assertIn("--read-only", args)
        self.assertIn("--security-opt=no-new-privileges", args)
        self.assertIn("--pull=never", args)
        self.assertEqual(args[args.index("--user")+1], "65534:65534")
        for opt in ("--volume", "--mount", "-v", "--privileged"):
            self.assertNotIn(opt, args)
        self.assertIn("-proc:none", args[-1])

    def test_atomic_response_only_once(self):
        obj = {"source": "class Main {}", "expected": "你好"}
        self.request.write_text(json.dumps(obj), encoding="utf8")
        returned = dict(status="passed", output="你好", ms=17)
        with patch.object(worker, "run", return_value=returned) as run:
            self.assertTrue(worker.process(self.request))
            self.assertEqual(json.loads(self.response.read_text(encoding="utf8")), returned)
            self.assertFalse(self.request.exists())
            self.request.write_text(json.dumps(obj), encoding="utf8")
            self.assertFalse(worker.process(self.request))
            run.assert_called_once_with(obj["source"], obj["expected"])
            self.assertEqual(list(self.q.iterdir()), [self.response])

    def test_rejects_non_protocol_jobs_and_invalid_filenames(self):
        with patch.object(worker, "run") as run:
            self.request.write_text('{"command":"not-a-job"}')
            self.assertTrue(worker.process(self.request))
            self.assertEqual(json.loads(self.response.read_text(encoding="utf8"))["status"], "infra_error")
            wrong = self.q / "arbitrary.request.json"
            wrong.write_text('{"source":"x","expected":"y"}')
            self.assertFalse(worker.process(wrong))
            run.assert_not_called()

    def test_refuses_links(self):
        original = self.q / "original"
        original.write_text('{"source":"class Main {}","expected":"x"}')
        self.request.hardlink_to(original)
        self.assertFalse(worker.safe_file(self.request))
        self.assertFalse(worker.process(self.request))
        self.assertFalse(self.response.exists())
        with self.assertRaises(ValueError):
            worker.atomic(self.request, b"")

    def test_oversized_values_rejected_before_docker(self):
        with patch.object(worker.subprocess, "Popen") as popen:
            for src, tgt in [("", "ok"), ("x"*16001, ""), ("x", "y"*2001), ("x", None), ("\udfff", "")]:
                self.assertEqual(worker.run(src, tgt)["status"], "infra_error")
            popen.assert_not_called()
        self.assertEqual(len(worker.clean("🚀"*3000)), 1100)


@unittest.skipUnless(os.getenv("TL_RUN_SANDBOX_TESTS") == "1", "requires WSL Docker and local JDK image")
class RealContainerTests(unittest.TestCase):
    def test_checks(self):
        cases = [
            ('System.out.println("你好");', '你好\r\n', 'passed'),
            ('System.out.println(new java.io.File("/var/run/docker.sock").exists());', 'false', 'passed'),
            ('System.out.println(missing());', '', 'compile_error'),
            ('System.out.print(12);', '13', 'mismatch'),
            ('throw new IllegalStateException("example");', '', 'runtime_error'),
            ('Thread.sleep(9000);', '', 'timeout'),
            ('for(int i=0;i<80000;i++) System.out.print("a");', '', 'runtime_error'),
        ]
        for statement, target, expected in cases:
            with self.subTest(expected=expected, statement=statement):
                source = "class Main { public static void main(String[] a) throws Exception {" + statement + "} }"
                result = worker.run(source, target)
                self.assertEqual(result["status"], expected, result)
                self.assertLessEqual(len(result["output"]), worker.LIMIT)


if __name__ == "__main__":
    unittest.main()
