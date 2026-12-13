"""Exercise ownership with independent connections to a temporary SQLite file."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from store import ClusterBus, Store, StoreError, Superseded


SAMPLE = {"title": "测试任务", "log": "AssertionError", "diff": "", "tests": "expected 5"}


class StoreTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.env = patch.dict(os.environ, TL_MYSQL_HOST="", TL_REDIS_HOST="", TL_LEASE_MS="12000")
        self.env.start()
        self.addCleanup(self.env.stop)
        self.a, self.b = self.connect(), self.connect()

    def connect(self):
        store = Store(self.path)
        self.addCleanup(store.close)
        return store

    def expect_error(self, status, method, *args):
        with self.assertRaises(StoreError) as e:
            method(*args)
        self.assertEqual(status, e.exception.status)

    def submit(self, key="delivery"):
        return self.a.submit(key, SAMPLE, "pilot")

    def test_parallel_delivery_conflicts_and_claim(self):
        nodes = [self.a, self.b] * 10
        with ThreadPoolExecutor(12) as pool:
            ids = set(pool.map(lambda s: s.submit("same", SAMPLE, "pilot"), nodes))
            claims = [w for w in pool.map(lambda s: s.claim(), nodes) if w]
        self.assertEqual(len(ids), 1)
        self.assertEqual(len(claims), 1)
        work = claims[0]
        self.assertIn(work["id"], ids)
        self.assertEqual(work["sample"], SAMPLE)
        self.assertEqual({}, work["checkpoint"])
        self.assertEqual([e["name"] for e in self.b.events(work["id"])], ["queue", "start"])
        self.assertEqual(self.a.list(), [self.b.get(work["id"])])
        self.assertEqual(work["id"], self.b.submit("same", dict(reversed(SAMPLE.items())), "pilot"))
        self.expect_error(409, self.b.submit, "same", SAMPLE, "rules")
        self.expect_error(409, self.b.submit, "same", dict(SAMPLE, log="changed"), "pilot")

    def test_pause_resume_cancel_and_retry(self):
        job = self.submit()
        original = self.a.claim()
        self.b.control(job, "pause")
        self.assertIsNone(self.a.claim())
        self.assertFalse(self.a.renew(original))
        self.expect_error(409, self.b.control, job, "retry")
        self.b.control(job, "resume")
        fresh = self.a.claim()
        self.assertEqual(fresh["attempt"], 2)
        self.assertRaises(Superseded, self.b.record, original, "bad", "late", {})
        self.assertFalse(self.a.complete(original, {}, None))
        self.assertTrue(self.a.complete(fresh, None, "offline"))
        self.assertEqual("offline", self.b.get(job)["error"])
        self.b.control(job, "retry")
        self.assertEqual(self.b.claim()["attempt"], 3)
        self.b.control(job, "cancel")
        self.assertIsNone(self.b.claim())
        self.expect_error(409, self.b.control, job, "resume")
        self.assertEqual("CANCELLED", self.a.get(job)["status"])
        self.assertIsNone(self.a.get(job)["error"])

    def test_expiry_and_renewal_use_clock_and_fence_stale_writers(self):
        job = self.submit()
        snapshot = {"votes": [{"role": "analyst"}], "next": "reviewer"}
        with patch("store.time.time_ns", return_value=10**9) as clock:
            first = self.a.claim()
            self.a.record(first, "opinion", "第一票", snapshot)
            clock.return_value += 11 * 10**9
            self.assertTrue(self.a.renew(first))
            clock.return_value += 11 * 10**9
            self.assertIsNone(self.b.claim())
            clock.return_value += 10**9
            self.assertFalse(self.a.renew(first))
            self.assertFalse(self.a.complete(first, {}, None))
            nxt = self.b.claim()
            self.assertEqual(nxt["checkpoint"], snapshot)
            self.assertEqual(nxt["attempt"], 2)
            self.assertRaises(Superseded, self.a.record, first, "opinion", "迟到", {})
            self.assertFalse(self.a.complete(first, {}, None))
            self.assertTrue(self.b.complete(nxt, {"millis": 13}, None))
        self.assertEqual({"millis": 13}, self.a.get(job)["report"])
        ev = self.a.events(job)
        self.assertEqual([e["name"] for e in ev], ["queue", "start", "opinion", "start", "done"])
        self.assertEqual(ev[3:], self.b.events(job, ev[2]["seq"]))
        self.assertEqual([], self.b.events(job, ev[-1]["seq"]))

    def test_three_expirations_end_automatic_recovery(self):
        job = self.submit()
        with patch("store.time.time_ns", return_value=10**9) as clock:
            for attempt in range(1, 4):
                self.assertEqual(attempt, self.a.claim()["attempt"])
                clock.return_value += 12 * 10**9
            self.assertIsNone(self.b.claim())
        self.assertEqual("FAILED", self.a.get(job)["status"])
        self.assertEqual("failed", self.a.events(job)[-1]["name"])

    def test_graceful_shutdown_releases_only_owned_work(self):
        job = self.submit()
        active = self.b.claim()
        self.b.record(active, "read_log", "L1", {"lines": ["L1"]})
        self.a.close()
        self.a.close()
        self.expect_error(503, self.a.list)
        other = self.connect()
        self.assertIsNone(other.claim())
        self.b.close()
        resumed = other.claim()
        self.assertEqual(job, resumed["id"])
        self.assertEqual({"lines": ["L1"]}, resumed["checkpoint"])
        self.assertTrue(other.complete(resumed, {"ok": True}, None))
        self.assertEqual("SUCCEEDED", self.connect().get(job)["status"])

    def test_event_and_checkpoint_roll_back_together(self):
        job = self.submit()
        work = self.a.claim()
        self.a.record(work, "read_log", "L1", {"version": 1})
        self.a._local.execute("""CREATE TRIGGER fail_step BEFORE INSERT ON tl_events
            WHEN NEW.name='bad' BEGIN SELECT RAISE(ABORT, 'event error'); END""")
        self.expect_error(503, self.a.record, work, "bad", "invalid", {"version": 2})
        self.a.close()
        self.assertEqual({"version": 1}, self.b.claim()["checkpoint"])
        self.assertNotIn("bad", [e["name"] for e in self.b.events(job)])

    def test_turn_revision_and_recent_window(self):
        job, unrelated = self.submit(), self.submit("another")
        for num in range(31):
            self.a.append_turn(job, "问题", "回答", ["L1", "L1", "T2"], num)
        self.assertEqual([], self.b.turns(unrelated))
        history = self.b.turns(job)
        self.assertEqual(30, len(history))
        self.assertEqual((2, 31), (history[0]["number"], history[-1]["number"]))
        self.assertEqual(history[-1]["sources"], ["L1", "T2"])

        def race(store):
            try:
                return store.append_turn(job, "q", "a", [], 31)["number"]
            except StoreError as e:
                return e.status
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual([32, 409], sorted(pool.map(race, [self.a, self.b])))
        self.assertEqual(32, self.a.turns(job)[-1]["number"])

    def test_notes_and_deleted_vector_cannot_reappear(self):
        job = self.submit()
        note = self.a.save_note(" 主题 ", "中文内容", job)
        self.assertEqual("主题", note["title"])
        self.assertEqual(self.b.notes(), [note])
        key = note["id"]
        self.a.put_vectors([(key, "one", b"abc"), ("builtin-test", "two", b"xyz")])
        self.b.put_vectors([(key, "three", b"\xff\x00")])
        self.assertEqual(("three", b"\xff\x00"), self.a.vectors()[key])
        self.b.delete_note(key)
        self.a.put_vectors([(key, "four", b"late")])
        self.assertEqual({"builtin-test": ("two", b"xyz")}, self.b.vectors())
        self.assertEqual([], self.a.notes())
        self.expect_error(403, self.a.delete_note, "builtin-test")
        self.expect_error(404, self.a.delete_note, key)

    def test_bad_input_does_not_create_turns_or_notes(self):
        job = self.submit()
        self.expect_error(400, self.a.append_turn, job, " ", "a", [], 0)
        self.expect_error(400, self.a.append_turn, job, "q", "a", ["x"] * 21, 0)
        self.expect_error(400, self.b.save_note, "空", "", job)
        self.expect_error(404, self.b.save_note, "题", "文字", "unknown")
        self.expect_error(404, self.b.events, "unknown")
        self.assertEqual([], self.a.notes())
        self.assertEqual([], self.b.turns(job))


class ClusterBusTests(unittest.TestCase):
    @patch("redis.Redis")
    def test_redis_notifications_and_fallback(self, client):
        conn = client.return_value
        bus = ClusterBus("unused", "test", "demo")
        self.addCleanup(bus.close)
        self.assertEqual("UP", bus.status())
        bus.signal("task")
        self.assertTrue(conn.pipeline.called)
        conn.brpop.side_effect = OSError("offline")
        bus.wait()
        self.assertEqual("DEGRADED", bus.status())
        with patch("store.time.sleep") as sleep:
            bus.wait()
            sleep.assert_called_once_with(.75)
        bus.heartbeat()
        self.assertEqual("UP", bus.status())
