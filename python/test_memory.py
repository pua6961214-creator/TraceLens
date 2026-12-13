"""Offline tests for keyword and hybrid search and scoped, versioned chat."""
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from memory import BUILTINS, LocalEmbeddings, Memory, guide
from store import Store, StoreError


class NotesTestCase(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, TL_MYSQL_HOST="", TL_EMBED_URL="")
        env.start()
        self.addCleanup(env.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.open_store()

    def open_store(self):
        self.store = Store(self.root)
        self.addCleanup(self.store.close)
        self.memory = Memory(self.store)

    def create_job(self, key, mode="rules"):
        job_id = self.store.submit(key, dict(title="例子", log="NameError", diff="", tests=""), mode)
        work = self.store.claim()
        self.store.record(work, "read_diff",
                          "D1 | @@ parser.py @@\nD2 | -def old():\nD3 | +def clean():\nD4 | irrelevant", {})
        report = dict(evidence={"L1": "NameError", "D2": "-def old():"},
                      finding={"label": "compile", "diagnosis": "名称不存在"})
        self.assertTrue(self.store.complete(work, report, None))
        return job_id

    def assert_error(self, status, func, *args):
        with self.assertRaises(StoreError) as captured:
            func(*args)
        self.assertEqual(captured.exception.status, status)


class KeywordTests(NotesTestCase):
    def test_keywords_aliases_and_chinese(self):
        for term, kind in (("cannot find symbol", "compile"), ("UnsupportedClassVersionError", "jdk"),
                           ("AssertionFailedError", "test"), ("No module named 'pandas'", "python"),
                           ("SyntaxError", "syntax"), ("ＮａｍｅＥｒｒｏｒ", "compile")):
            with self.subTest(term=term):
                self.assertEqual(self.memory.search(term, 1)[0]["id"], "builtin-" + kind)
                self.assertEqual(guide(term), BUILTINS["builtin-" + kind]["body"])
        note = self.memory.save("方法改名", "核对 OldParser_V2 的调用！")
        self.assertEqual(self.memory.search("发现方法改名需要怎么处理", 1)[0], note)
        self.assertEqual(self.memory.search("oldparser_v2()", 1)[0], note)
        self.assertEqual(self.memory.search("", 1), [note])
        self.assertEqual(self.memory.search("ZXQ_NEVER_THERE", 1), [])

    def test_input_limits_and_readonly_cards(self):
        self.assert_error(400, self.memory.save, " ", "x")
        self.assert_error(400, self.memory.save, "test", "x" * 4001)
        self.assert_error(404, self.memory.save, "test", "x", "missing")
        self.assert_error(403, self.memory.delete, "builtin-compile")
        self.assert_error(404, self.memory.delete, "missing")
        self.assert_error(400, self.memory.search, "name", 0)
        self.assert_error(400, self.memory.retrieve, "name", 101)
        self.assertTrue(all(note["builtin"] for note in self.memory.search("")))

    def test_offline_recall_prioritizes_exact_signatures(self):
        self.assertFalse(self.memory.vector_ready())
        self.assertEqual(self.memory.retrieve(""), [])
        query = "Parser error: cannot find symbol normalize"
        self.assertEqual([n["id"] for n in self.memory.recall(query)], ["builtin-compile"])
        saved = [self.memory.save(f"ParserFlow7 {i}", "a" * 400) for i in range(5)]
        snippets = self.memory.recall("ParserFlow7")
        self.assertEqual(len(snippets), 3)
        for hit in snippets:
            self.assertEqual(hit["source"], "lexical")
            self.assertEqual(len(hit["body"]), 360)
            self.assertIn(hit["id"], {n["id"] for n in saved})

    def test_multi_turn_history_stays_local_to_current_job(self):
        job, other = self.create_job("a"), self.create_job("b")
        self.store.append_turn(other, "secret", "other answer", [], 0)
        with patch("pilot.route", return_value={"model": "test", "answer": "见变更",
                                                "compressed": False, "fallback": True}):
            turn = self.memory.ask(job, "What happened to oldParserName?", 0)
        self.assertEqual(turn["number"], 1)
        self.assertIn("test（备用）", turn["sources"])
        self.assertIn("D3", turn["sources"])
        self.assertNotIn("D4", turn["sources"])
        self.assertIn("clean()", turn["answer"])
        self.assertEqual(self.memory.search("oldParserName"), [])
        note = self.memory.save("调用点", "oldParserName", job)
        self.assertEqual(self.memory.search("oldParserName")[0]["jobId"], job)
        self.memory.delete(note["id"])
        self.assertEqual(self.store.turns(job), [turn])
        with patch("pilot.followup", return_value={"model": "reviewer", "answer": "OK", "compressed": True}) as mock:
            second = self.memory.ask(job, "下一步", 1)
        self.assertEqual(mock.call_args.args[0]["history"], [dict(question=turn["question"], answer=turn["answer"])])
        self.assertIn("较早对话摘要", second["sources"])

    def test_chat_version_and_model_failure_leave_history_untouched(self):
        job = self.create_job("job")
        repair = self.create_job("repair", "repair")
        for i in range(35):
            self.store.append_turn(job, f"问{i}", f"答{i}", [], i)
        with patch("pilot.followup", side_effect=OSError("offline")) as followup:
            self.assert_error(409, self.memory.ask, repair, "追问", 0)
            self.assert_error(409, self.memory.ask, job, "追问", 30)
            self.assert_error(400, self.memory.ask, job, "", 35)
            self.assert_error(400, self.memory.ask, job, "追问", True)
            followup.assert_not_called()
            self.assert_error(503, self.memory.ask, job, "追问", 35)
            self.assertEqual(len(followup.call_args.args[0]["history"]), 30)
        self.assertEqual(self.store.turns(job)[-1]["number"], 35)


class HybridTests(NotesTestCase):
    def setUp(self):
        super().setUp()
        requests = self.requests = []

        class Endpoint(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send_rows(self, rows):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(dict(data=rows)).encode())

            def do_GET(self):
                self.send_rows([dict(id="tracelens-embed")])

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                texts = payload["input"]
                requests.append(texts)
                rows = []
                for i, text in enumerate(texts):
                    vector = [0.0] * self.server.dimension
                    vector[0 if "连接池" in text or "pool timeout" in text else 1] = 3.0
                    rows.append(dict(index=0 if self.server.duplicate else i, embedding=vector))
                self.send_rows(list(reversed(rows)))

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Endpoint)
        self.addCleanup(self.server.server_close)
        self.server.dimension, self.server.duplicate = 1024, False
        thread = threading.Thread(target=self.server.serve_forever, args=(.02,), daemon=True)
        thread.start()
        self.addCleanup(self.server.shutdown)
        self.endpoint = f"http://127.0.0.1:{self.server.server_port}"
        self.memory = Memory(self.store, self.endpoint)

    def test_cross_language_order_cache_and_model_fingerprint(self):
        self.assertTrue(self.memory.vector_ready())
        note = self.memory.save("数据库连接池耗尽", "排查事务和连接泄漏")
        self.assertEqual(self.memory.search("pool timeout"), [])
        match = self.memory.retrieve("pool timeout", 1)[0]
        self.assertEqual(match["note"], note)
        self.assertEqual((match["source"], match["cosine"], match["lexical"]), ("hybrid", 1, 0))
        cached = self.store.vectors()
        self.assertEqual(len(cached), len(BUILTINS) + 1)
        self.assertEqual(len(cached[note["id"]][1]), 4096)
        self.store.close()
        self.open_store()
        memory = Memory(self.store, self.endpoint)
        self.requests.clear()
        self.assertEqual(memory.retrieve("pool timeout")[0]["note"], note)
        self.assertEqual(len(self.requests), 1)
        self.assertTrue(self.requests[0][0].startswith("Instruct:"))
        with patch.object(LocalEmbeddings, "version", "new-model"):
            memory.retrieve("pool timeout")
        self.assertNotEqual(cached[note["id"]][0], self.store.vectors()[note["id"]][0])
        memory.delete(note["id"])
        self.assertNotIn(note["id"], self.store.vectors())
        self.assertEqual(memory.retrieve("pool timeout"), [])

    def test_invalid_vectors_fall_back_without_polluting_the_cache(self):
        for dimension, duplicate in ((4, False), (1024, True)):
            self.server.dimension, self.server.duplicate = dimension, duplicate
            match = self.memory.retrieve("cannot find symbol", 1)[0]
            self.assertEqual((match["source"], match["note"]["id"]), ("lexical", "builtin-compile"))
            self.assertEqual(self.store.vectors(), {})

    def test_partial_indexing_and_rerank(self):
        for i in range(16):
            self.memory.save(f"card{i}", "内容")
        hits = self.memory.retrieve("UnsupportedClassVersionError", 5)
        self.assertEqual(hits[0]["note"]["id"], "builtin-jdk")
        self.assertGreater(hits[0]["score"], hits[1]["score"])
        self.assertEqual([len(batch) for batch in self.requests], [1, 4, 4, 4])
        self.assertEqual(len(self.store.vectors()), 12)
        self.assertEqual([n["id"] for n in self.memory.recall("NameError") if n["id"].startswith("builtin-")],
                         ["builtin-compile"])


if __name__ == "__main__":
    unittest.main()
