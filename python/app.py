"""Local FastAPI workbench. Run python python/app.py from the repository root."""
import asyncio
import json
import logging
import os
import re
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

import diagnosis
import pilot
import repair
from memory import Memory
from store import Store, StoreError, Superseded

ROOT = Path(__file__).resolve().parents[1]
MODES = {"rules", "pilot", "council", "duet", "agent", "ollama", "qwen", "repair"}
CLOSED = {"SUCCEEDED", "FAILED", "CANCELLED", "PAUSED"}
TERMINAL = {"cancel", "pause", "done", "failed"}
LOG = logging.getLogger("tracelens")


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Sample(Body):
    title: str = Field(min_length=1, max_length=160)
    log: str = Field(min_length=1)
    diff: str | None = ""
    tests: str | None = None


class Question(Body):
    question: str = Field(min_length=1, max_length=2000)
    expectedCount: int = Field(ge=0)


class Note(Body):
    title: str
    body: str
    jobId: str | None = None


class Workers:
    """Two local workers. Lease renewal never waits for the inference threads."""
    def __init__(self, store, knowledge):
        self.store, self.knowledge = store, knowledge
        self.stopping = threading.Event()
        self.wake = threading.Event()
        self.threads = []

    def start(self):
        tasks = [self.loop, self.loop]
        if self.store.bus:
            tasks.append(self.heartbeat)
        for task in tasks:
            thread = threading.Thread(target=task, daemon=True)
            thread.start()
            self.threads.append(thread)

    def stop(self):
        self.stopping.set()
        self.wake.set()
        for t in self.threads:
            t.join(2)
        if not any(t.is_alive() for t in self.threads):
            self.store.close()

    def heartbeat(self):
        while not self.stopping.wait(3):
            self.store.bus.heartbeat()

    def signal(self, job):
        if self.store.bus:
            self.store.bus.signal(job)
        self.wake.set()

    def loop(self):
        while not self.stopping.is_set():
            try:
                work = self.store.claim()
                if work:
                    self.execute(work)
                elif self.store.bus:
                    self.store.bus.wait()
                else:
                    self.wake.wait(0.25)
                    self.wake.clear()
            except Exception:
                LOG.exception("Job queue error")
                self.stopping.wait(1)

    def execute(self, work):
        done = threading.Event()
        lost = threading.Event()

        def renew():
            while not done.wait(self.store.lease_ms / 3000):
                if self.stopping.is_set():
                    return
                try:
                    if not self.store.renew(work):
                        lost.set()
                        return
                except Exception:
                    LOG.warning("Lease renewal failed for %s", work["id"])

        def emit(name, detail, checkpoint):
            if lost.is_set() or self.stopping.is_set():
                raise Superseded()
            if not isinstance(detail, str):
                detail = json.dumps(detail, ensure_ascii=False)
            self.store.record(work, name, detail, checkpoint)

        pulse = threading.Thread(target=renew, daemon=True)
        pulse.start()
        try:
            if work["mode"] == "repair":
                report = repair.run(work["sample"], work["checkpoint"], emit)
            else:
                report = diagnosis.run(work["sample"], work["mode"], work["checkpoint"], self.knowledge, emit)
            if not self.stopping.is_set():
                self.store.complete(work, report, None)
        except Superseded:
            return
        except Exception as exc:
            LOG.warning("Job %s failed (%s)", work["id"], type(exc).__name__)
            if self.stopping.is_set():
                return
            if isinstance(exc, OSError):
                error = "模型或验证服务不可用，请检查本地端点后重试。"
            elif isinstance(exc, (ValueError, RuntimeError)):
                error = str(exc)[:220]
            else:
                error = f"执行异常（{type(exc).__name__}），请查看工具记录。"
            self.store.complete(work, None, error)
        finally:
            done.set()
            pulse.join(1)


def create_app(data=None):
    @asynccontextmanager
    async def lifespan(server):
        nonlocal store, knowledge, workers
        store = Store(Path(data or os.getenv("TL_DATA", ROOT / "data")))
        knowledge = Memory(store)
        workers = Workers(store, knowledge)
        server.state.store = store
        workers.start()
        try:
            yield
        finally:
            await run_in_threadpool(workers.stop)

    store = knowledge = workers = None
    server = FastAPI(title="TraceLens", lifespan=lifespan)
    cases = [json.loads(f.read_text(encoding="utf-8")) for f in sorted((ROOT/"cases").glob("[0-9][0-9].json"))]

    @server.exception_handler(StoreError)
    async def store_error(_, exc):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status)

    @server.exception_handler(RequestValidationError)
    async def bad_input(_, exc):
        return JSONResponse({"detail": "请检查请求字段、类型和长度。"}, status_code=400)

    @server.middleware("http")
    async def limit(request: Request, call_next):
        if request.method == "POST":
            length = request.headers.get("content-length")
            if length and (not length.isdecimal() or int(length) > 2_097_152):
                return JSONResponse({"detail": "请求过大"}, status_code=413)
            if not length:
                size = 0
                chunks = []
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > 2_097_152:
                        return JSONResponse({"detail": "请求过大"}, status_code=413)
                    chunks.append(chunk)
                request._body = b"".join(chunks)
        return await call_next(request)

    @server.get("/api/health")
    async def health():
        primary, strong, peer, embed = await asyncio.gather(
            *(run_in_threadpool(pilot.ready, backend) for backend in (pilot.CODE, pilot.STRONG, pilot.SMALL)),
            run_in_threadpool(knowledge.vector_ready))
        names = [b.name for b, ok in ((pilot.STRONG, strong), (pilot.CODE, primary), (pilot.SMALL, peer)) if ok]
        return dict(status="UP", runtime="LangChain + LangGraph", workers=2, node=store.node,
                    storage="MySQL" if store.shared else "SQLite",
                    redis=store.bus.status() if store.bus else "OFF", duet=True, qwen=primary,
                    strong=strong, council=primary and peer and pilot.CODE.url != pilot.SMALL.url,
                    pilot=bool(names), embedding=embed, repair=bool(names) and repair.ready(),
                    primaryName=names[0] if names else "", peerName=names[1] if len(names)>1 else "单模型降级")

    @server.get("/api/samples")
    def samples():
        return cases

    @server.get("/api/jobs")
    def jobs():
        return store.list()

    @server.post("/api/jobs")
    def submit(sample: Sample, mode: str = "rules", idempotency_key: str | None = Header(None)):
        delivery = str(uuid.uuid4()) if idempotency_key is None else idempotency_key
        if (mode not in MODES or not sample.title.strip() or not sample.log.strip()
                or not re.fullmatch(r"[A-Za-z0-9_:.\-]{1,128}", delivery)):
            raise HTTPException(400, "模式、标题、日志或投递号无效")
        if mode == "repair":
            if (len(sample.log)>16000 or sample.tests is None or len(sample.tests)>2000
                    or (sample.diff or "").strip()):
                raise HTTPException(400, "请提交单文件 Python 源码与预期输出")
            if not repair.ready():
                raise HTTPException(503, "请先启动 Docker 验证进程")
        obj = sample.model_dump()
        if len(json.dumps(obj, ensure_ascii=False)) > 1_000_000:
            raise HTTPException(413)
        job = store.get(store.submit(delivery, obj, mode))
        if job["status"] == "QUEUED":
            workers.signal(job["id"])
        return job

    @server.get("/api/jobs/{job_id}")
    def job(job_id: str):
        return store.get(job_id)

    @server.get("/api/jobs/{job_id}/history")
    def history(job_id: str, after: int = Query(0, ge=0, le=2**63-1)):
        return store.events(job_id, after)

    @server.get("/api/jobs/{job_id}/events")
    async def events(job_id: str, request: Request, after: int = Query(0, ge=0, le=2**63-1),
                     last_event_id: int | None = Header(None, ge=0, le=2**63-1)):
        await run_in_threadpool(store.get, job_id)

        async def generate():
            cursor = after if last_event_id is None else last_event_id
            idle = 0
            while not await request.is_disconnected():
                job = await run_in_threadpool(store.get, job_id)
                batch = await run_in_threadpool(store.events, job_id, cursor)
                for event in batch:
                    cursor = event["seq"]
                    yield f"id: {cursor}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
                if job["status"] in CLOSED and (not batch or batch[-1]["name"] in TERMINAL):
                    return
                idle = 0 if batch else idle + 1
                if idle >= 40:
                    yield ": keepalive\n\n"
                    idle = 0
                await asyncio.sleep(.3)

        return StreamingResponse(generate(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @server.get("/api/jobs/{job_id}/chat")
    def chat(job_id: str):
        return store.turns(job_id)

    @server.post("/api/jobs/{job_id}/chat")
    def ask(job_id: str, item: Question):
        return knowledge.ask(job_id, item.question, item.expectedCount)

    @server.post("/api/jobs/{job_id}/{action}")
    def control(job_id: str, action: str):
        if action not in ("pause", "resume", "cancel", "retry"):
            raise HTTPException(404)
        store.control(job_id, action)
        workers.signal(job_id)
        return store.get(job_id)

    @server.get("/api/retrieval")
    def retrieval(q: str = Query(min_length=1, max_length=600)):
        if not q.strip():
            raise HTTPException(400)
        return knowledge.retrieve(q)

    @server.get("/api/notes")
    def notes(q: str = Query("", max_length=600)):
        return knowledge.search(q)

    @server.post("/api/notes")
    def save(item: Note):
        return knowledge.save(item.title, item.body, item.jobId)

    @server.delete("/api/notes/{note_id}", status_code=204)
    def delete(note_id: str):
        knowledge.delete(note_id)

    server.mount("/", StaticFiles(directory=ROOT/"web", html=True), name="web")
    return server


app = create_app()

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("TL_PORT", "8887")), timeout_graceful_shutdown=5)
