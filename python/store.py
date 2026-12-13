"""Durable tasks, trace events, chat and retrieval state for the Python workbench.

SQL owns the work. Redis is a bounded, lossy notification channel only. Each
committed step saves the graph checkpoint and its corresponding event together.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
import uuid


class StoreError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


class Superseded(Exception):
    """The task was paused, cancelled, expired or reclaimed by another worker."""


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _checked(value, limit, field):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise StoreError(400, f"{field}不能为空且最多 {limit} 字")
    return value.strip()


class ClusterBus:
    def __init__(self, host, node, database):
        import redis
        from redis.backoff import NoBackoff
        from redis.retry import Retry

        self._errors = (redis.RedisError, OSError)
        self._redis = redis.Redis(
            host=host, port=int(os.getenv("TL_REDIS_PORT", "6379")),
            password=os.getenv("TL_REDIS_PASSWORD") or None,
            socket_connect_timeout=0.75, socket_timeout=2.5,
            retry=Retry(NoBackoff(), 0),
        )
        prefix = f"tracelens:python:{database}"
        self._node = f"{prefix}:node:{node}"
        self._key = f"{prefix}:ready"
        self._online = threading.Event()
        self.heartbeat()

    def heartbeat(self):
        try:
            self._redis.setex(self._node, 12, "ready")
            self._online.set()
        except self._errors:
            self._online.clear()

    def signal(self, job_id):
        if not self._online.is_set():
            return
        try:
            with self._redis.pipeline() as pipe:
                pipe.lpush(self._key, job_id).ltrim(self._key, 0, 999).expire(self._key, 60).execute()
        except self._errors:
            self._online.clear()

    def wait(self):
        # Even a lost or stale notification leads to a durable SQL scan.
        if not self._online.is_set():
            time.sleep(0.75)
            return
        try:
            self._redis.brpop(self._key, timeout=1)
        except self._errors:
            self._online.clear()

    def status(self):
        return "UP" if self._online.is_set() else "DEGRADED"

    def close(self):
        self._online.clear()
        self._redis.close()


class _Transaction:
    def __init__(self, cursor, shared):
        self.cursor, self.shared = cursor, shared
        self.lock = " FOR UPDATE" if shared else ""
        self.clock = "CAST(UNIX_TIMESTAMP(CURRENT_TIMESTAMP(3))*1000 AS SIGNED)" if shared else "tl_ms()"

    def execute(self, sql, *params):
        self.cursor.execute(sql.replace("?", "%s") if self.shared else sql, params)
        return self.cursor.rowcount

    def one(self, sql, *params):
        self.execute(sql, *params)
        row = self.cursor.fetchone()
        return dict(row) if row else None

    def all(self, sql, *params):
        self.execute(sql, *params)
        return [dict(row) for row in self.cursor.fetchall()]

    def now(self):
        return self.one(f"SELECT {self.clock} AS ms")["ms"]

    def require(self, job_id, lock=False):
        row = self.one("SELECT status,attempt FROM tl_jobs WHERE id=?" + (self.lock if lock else ""), job_id)
        if row is None:
            raise StoreError(404, "任务不存在")
        return row

    def event(self, job_id, attempt, name, detail):
        self.execute(f"INSERT INTO tl_events(id,attempt,name,detail,time) VALUES(?,?,?,?,{self.clock})",
                     job_id, attempt, name, detail)


_PUBLIC = "id,title,status,mode,created,updated,attempt,error,report"
_CONTROL = {
    "pause": ({"QUEUED", "RUNNING"}, "PAUSED"),
    "resume": ({"PAUSED"}, "QUEUED"),
    "retry": ({"FAILED"}, "QUEUED"),
    "cancel": ({"QUEUED", "RUNNING", "PAUSED"}, "CANCELLED"),
}


class Store:
    """One local WAL connection, or a separate MySQL connection per transaction.

    tl_ tables and the database file are deliberately separate from earlier
    releases. Graph checkpoints are JSON data, never serialized executables.
    """
    def __init__(self, data: Path):
        self.node = os.getenv("TL_NODE", "local")
        self.lease_ms = int(os.getenv("TL_LEASE_MS", "15000"))
        if not 1000 <= self.lease_ms <= 600_000:
            raise ValueError("TL_LEASE_MS must be between 1000 and 600000")
        host = os.getenv("TL_MYSQL_HOST")
        self.shared = bool(host)
        self.bus = None
        self._lock = threading.Lock()
        self._closed = False
        self._owner = str(uuid.uuid4())
        self._local = None
        self._db_errors = (sqlite3.Error,)
        if self.shared:
            import pymysql
            from pymysql.constants import CLIENT
            self._db_errors = (pymysql.MySQLError,)
            self._params = dict(
                host=host, port=int(os.getenv("TL_MYSQL_PORT", "3306")),
                user=os.environ["TL_MYSQL_USER"], password=os.getenv("TL_MYSQL_PASSWORD", ""),
                database=os.getenv("TL_MYSQL_DATABASE", "tracelens_python"),
                charset="utf8mb4", binary_prefix=True, cursorclass=pymysql.cursors.DictCursor,
                client_flag=CLIENT.FOUND_ROWS, connect_timeout=3, read_timeout=10, write_timeout=10,
                init_command="SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED",
            )
        else:
            data = Path(data)
            data.mkdir(parents=True, exist_ok=True)
            self._local = sqlite3.connect(data / "tracelens-python.db", timeout=5,
                                          isolation_level=None, check_same_thread=False)
            self._local.row_factory = sqlite3.Row
            self._local.create_function("tl_ms", 0, lambda: time.time_ns() // 1_000_000)
            self._local.execute("PRAGMA journal_mode=WAL")
        try:
            self._schema()
            redis_host = os.getenv("TL_REDIS_HOST")
            if self.shared and redis_host:
                self.bus = ClusterBus(redis_host, self.node, self._params["database"])
        except BaseException:
            if self._local:
                self._local.close()
            raise

    @contextmanager
    def _tx(self, write=False):
        if self.shared:
            import pymysql
            if self._closed:
                raise StoreError(503, "任务库已关闭")
            try:
                with pymysql.connect(**self._params) as db, db.cursor() as cursor:
                    db.begin()
                    yield _Transaction(cursor, True)
                    db.commit()
                    # Closing the connection on error rolls back any uncommitted changes.
            except self._db_errors as exc:
                raise StoreError(503, "MySQL 事务失败") from exc
        else:
            with self._lock:
                if self._closed:
                    raise StoreError(503, "任务库已关闭")
                try:
                    with self._local as db:
                        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                        yield _Transaction(db.cursor(), False)
                except sqlite3.Error as exc:
                    raise StoreError(503, "SQLite 事务失败") from exc

    def _schema(self):
        opts = " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin" if self.shared else ""
        serial = "BIGINT AUTO_INCREMENT PRIMARY KEY" if self.shared else "INTEGER PRIMARY KEY AUTOINCREMENT"
        pending = ", INDEX pending(status,lease,created)" if self.shared else ""
        history = ", INDEX history(id,seq)" if self.shared else ""
        with self._tx(True) as tx:
            tx.execute(f"""CREATE TABLE IF NOT EXISTS tl_jobs(
                id CHAR(36) PRIMARY KEY, delivery VARCHAR(128) UNIQUE NOT NULL, title VARCHAR(200),
                mode VARCHAR(20), sample MEDIUMTEXT, status VARCHAR(16) NOT NULL,
                created BIGINT, updated BIGINT, attempt INT NOT NULL DEFAULT 0,
                lease BIGINT NOT NULL DEFAULT 0, owner CHAR(36), checkpoint MEDIUMTEXT,
                report MEDIUMTEXT, error TEXT{pending}){opts}""")
            tx.execute(f"""CREATE TABLE IF NOT EXISTS tl_events(
                seq {serial}, id CHAR(36), attempt INT, name VARCHAR(40),
                detail MEDIUMTEXT, time BIGINT{history}){opts}""")
            tx.execute(f"""CREATE TABLE IF NOT EXISTS tl_chat(
                job_id CHAR(36), turn_no INT, question TEXT, answer TEXT, sources TEXT,
                created BIGINT, PRIMARY KEY(job_id,turn_no)){opts}""")
            tx.execute(f"""CREATE TABLE IF NOT EXISTS tl_notes(
                id CHAR(36) PRIMARY KEY, title VARCHAR(120), body TEXT,
                job_id CHAR(36), created BIGINT){opts}""")
            tx.execute(f"""CREATE TABLE IF NOT EXISTS tl_vectors(
                id VARCHAR(128) PRIMARY KEY, fingerprint CHAR(64), embedding BLOB){opts}""")
            if not self.shared:
                tx.execute("CREATE INDEX IF NOT EXISTS tl_pending ON tl_jobs(status,lease,created)")
                tx.execute("CREATE INDEX IF NOT EXISTS tl_history ON tl_events(id,seq)")

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._local:
                try:
                    # Leave concurrent instances alone. Crashes recover by lease expiry.
                    self._local.execute("UPDATE tl_jobs SET lease=0 WHERE owner=? AND status='RUNNING'",
                                        (self._owner,))
                finally:
                    self._local.close()
            if self.bus:
                self.bus.close()

    def submit(self, delivery, sample_dict, mode):
        raw, job_id = _json(sample_dict), str(uuid.uuid4())
        sql = """INSERT INTO tl_jobs(id,delivery,title,mode,sample,status,created,updated,checkpoint)
                 VALUES(?,?,?,?,?,'QUEUED',?,?,'{}')"""
        if not self.shared:
            sql += " ON CONFLICT(delivery) DO NOTHING"
        with self._tx(True) as tx:
            now = tx.now()
            try:
                inserted = tx.execute(sql, job_id, delivery, sample_dict["title"], mode, raw, now, now)
            except self._db_errors as exc:
                if not self.shared or exc.args[0] != 1062:
                    raise
                inserted = 0
            if inserted:
                tx.event(job_id, 0, "queue", "已接收构建材料")
                return job_id
            old = tx.one("SELECT id,sample,mode FROM tl_jobs WHERE delivery=?", delivery)
            if not old or old["sample"] != raw or old["mode"] != mode:
                raise StoreError(409, "同一投递号的内容不一致")
            return old["id"]

    @staticmethod
    def _job(row):
        if not row:
            raise StoreError(404, "任务不存在")
        if row["report"] is not None:
            row["report"] = json.loads(row["report"])
        return row

    def get(self, job_id):
        with self._tx() as tx:
            return self._job(tx.one(f"SELECT {_PUBLIC} FROM tl_jobs WHERE id=?", job_id))

    def list(self):
        with self._tx() as tx:
            rows = tx.all(f"SELECT {_PUBLIC} FROM tl_jobs ORDER BY created DESC,id DESC LIMIT 100")
        return [self._job(row) for row in rows]

    def events(self, job_id, after=0):
        with self._tx() as tx:
            tx.require(job_id)
            return tx.all("SELECT seq,attempt,name,detail,time FROM tl_events WHERE id=? AND seq>? ORDER BY seq",
                          job_id, after)

    def control(self, job_id, action):
        with self._tx(True) as tx:
            job = tx.require(job_id, lock=True)
            if action not in _CONTROL or job["status"] not in _CONTROL[action][0]:
                raise StoreError(409, "当前状态不能执行该操作")
            state = _CONTROL[action][1]
            tx.execute("UPDATE tl_jobs SET status=?,updated=?,lease=0,error=NULL WHERE id=?",
                       state, tx.now(), job_id)
            tx.event(job_id, job["attempt"], action, state)

    def claim(self):
        with self._tx(True) as tx:
            lock = " FOR UPDATE SKIP LOCKED" if self.shared else ""
            row = tx.one(f"""SELECT id,attempt,status,sample,mode,checkpoint FROM tl_jobs
                WHERE status='QUEUED' OR (status='RUNNING' AND lease<={tx.clock})
                ORDER BY created,id LIMIT 1{lock}""")
            if row is None:
                return None
            job_id, attempt, now = row["id"], row["attempt"] + 1, tx.now()
            if row["status"] == "RUNNING" and attempt > 3:
                tx.execute("UPDATE tl_jobs SET status='FAILED',updated=?,error=?,lease=0 WHERE id=?",
                           now, "连续三次执行超时", job_id)
                tx.event(job_id, attempt - 1, "failed", "已达到自动恢复上限")
                return None
            tx.execute("""UPDATE tl_jobs SET status='RUNNING',attempt=?,lease=?,updated=?,owner=?,error=NULL
                          WHERE id=?""", attempt, now + self.lease_ms, now, self._owner, job_id)
            saved = json.loads(row["checkpoint"])
            tx.event(job_id, attempt, "start", f"{self.node} LangGraph 第 {attempt} 次执行" +
                     ("，已恢复检查点" if saved else ""))
            return dict(id=job_id, attempt=attempt, sample=json.loads(row["sample"]),
                        mode=row["mode"], checkpoint=saved)

    @staticmethod
    def _write_owned(tx, work, updates, *values):
        # Use the database clock in the conditional write, not a timestamp
        # captured before an earlier call to a model or tool.
        return tx.execute(f"""UPDATE tl_jobs SET {updates} WHERE id=? AND attempt=?
                          AND status='RUNNING' AND lease>{tx.clock}""",
                          *values, work["id"], work["attempt"]) == 1

    def renew(self, work):
        with self._tx(True) as tx:
            return self._write_owned(tx, work, f"lease={tx.clock}+?", self.lease_ms)

    def record(self, work, name, detail, checkpoint):
        snapshot = _json(checkpoint)
        with self._tx(True) as tx:
            if not self._write_owned(tx, work, f"checkpoint=?,updated={tx.clock},lease={tx.clock}+?",
                                     snapshot, self.lease_ms):
                raise Superseded()
            tx.event(work["id"], work["attempt"], name, detail)

    def complete(self, work, report, error):
        status = "SUCCEEDED" if error is None else "FAILED"
        raw = None if report is None else _json(report)
        with self._tx(True) as tx:
            ok = self._write_owned(tx, work, f"status=?,report=?,error=?,lease=0,updated={tx.clock}",
                                   status, raw, error)
            if ok:
                tx.event(work["id"], work["attempt"], "done" if error is None else "failed",
                         "已保存报告" if error is None else error)
            return ok

    def turns(self, job_id):
        with self._tx() as tx:
            tx.require(job_id)
            rows = tx.all("""SELECT turn_no AS number,question,answer,sources,created AS time
                             FROM tl_chat WHERE job_id=? ORDER BY turn_no DESC LIMIT 30""", job_id)
        return [dict(row, sources=json.loads(row["sources"])) for row in reversed(rows)]

    def append_turn(self, job_id, question, answer, sources, expected_count):
        question = _checked(question, 2000, "问题")
        answer = _checked(answer, 8000, "回答")
        if type(expected_count) is not int or not 0 <= expected_count < 2_147_483_647:
            raise StoreError(400, "对话版本无效")
        if not isinstance(sources, (list, tuple)) or len(sources) > 20:
            raise StoreError(400, "来源最多 20 条")
        refs = list(dict.fromkeys(_checked(s, 256, "来源") for s in sources))
        with self._tx(True) as tx:
            tx.require(job_id, lock=True)
            row = tx.one("SELECT COALESCE(MAX(turn_no),0) AS revision FROM tl_chat WHERE job_id=?", job_id)
            if row["revision"] != expected_count:
                raise StoreError(409, "对话已更新，请刷新后重新提问")
            now = tx.now()
            tx.execute("INSERT INTO tl_chat(job_id,turn_no,question,answer,sources,created) VALUES(?,?,?,?,?,?)",
                       job_id, expected_count + 1, question, answer, _json(refs), now)
            return dict(number=expected_count + 1, question=question, answer=answer, sources=refs, time=now)

    def notes(self):
        with self._tx() as tx:
            rows = tx.all("SELECT id,title,body,job_id,created FROM tl_notes ORDER BY created DESC,id")
        return [dict(id=r["id"], title=r["title"], body=r["body"], jobId=r["job_id"],
                     builtin=False, time=r["created"]) for r in rows]

    def save_note(self, title, body, job_id=None):
        title, body = _checked(title, 120, "标题"), _checked(body, 4000, "正文")
        if job_id is not None and not isinstance(job_id, str):
            raise StoreError(400, "无效的任务 ID")
        origin = (job_id or "").strip()
        with self._tx(True) as tx:
            if origin:
                tx.require(origin)
            note_id, now = str(uuid.uuid4()), tx.now()
            tx.execute("INSERT INTO tl_notes(id,title,body,job_id,created) VALUES(?,?,?,?,?)",
                       note_id, title, body, origin, now)
            return dict(id=note_id, title=title, body=body, jobId=origin, builtin=False, time=now)

    def delete_note(self, note_id):
        if note_id.startswith("builtin-"):
            raise StoreError(403, "内置知识卡片只读")
        with self._tx(True) as tx:
            if not tx.execute("DELETE FROM tl_notes WHERE id=?", note_id):
                raise StoreError(404, "知识卡片不存在")
            tx.execute("DELETE FROM tl_vectors WHERE id=?", note_id)

    def vectors(self):
        with self._tx() as tx:
            rows = tx.all("SELECT id,fingerprint,embedding FROM tl_vectors")
        return {r["id"]: (r["fingerprint"], r["embedding"]) for r in rows}

    def put_vectors(self, rows):
        conflict = "ON DUPLICATE KEY UPDATE" if self.shared else "ON CONFLICT(id) DO UPDATE SET"
        with self._tx(True) as tx:
            for note_id, fingerprint, data in sorted(rows, key=lambda r: r[0]):
                # Embeddings are computed outside SQL. A deleted note must not
                # reappear in the cache after a late embedding response.
                if not note_id.startswith("builtin-"):
                    if not tx.one("SELECT id FROM tl_notes WHERE id=?" + tx.lock, note_id):
                        continue
                tx.execute(f"""INSERT INTO tl_vectors(id,fingerprint,embedding) VALUES(?,?,?)
                            {conflict} fingerprint=?,embedding=?""",
                           note_id, fingerprint, data, fingerprint, data)
