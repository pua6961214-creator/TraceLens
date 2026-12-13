"""A local, single-purpose Docker broker. Never pass a job value to a command line."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import threading
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_QUEUE = ROOT / "data" / "repair-queue"
WSL = [str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "wsl.exe"),
       "-d", "TraceLensLab", "-u", "root", "--exec", "docker"]
IMAGE = "eclipse-temurin:21-jdk-alpine"
REQUEST = re.compile(r"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\.request\.json")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
LIMIT = 2200
TIMEOUT = 18
# No mounted code or output. The shell never evaluates any submitted text.
# 11 = compiler failure, 12 = program failure, 13 = container-local timeout.
SCRIPT = r"""
set -u
umask 077
cat > Main.java || exit 90
printf '\nTL_BEGIN\n' >&2
timeout -s KILL 8 javac -proc:none -J-Xmx96m -J-XX:ActiveProcessorCount=1 -J-XX:+UseSerialGC \
  -J-Duser.language=en -J-Duser.country=US -encoding UTF-8 -d /tmp Main.java </dev/null
rc=$?
case "$rc" in
  0) ;;
  137|124) exit 13 ;;
  *) exit 11 ;;
esac
printf '\nTL_RUN\n' >&2
timeout -s KILL 4 java -Dfile.encoding=UTF-8 -Duser.home=/tmp -XX:ActiveProcessorCount=1 \
  -XX:+UseSerialGC -Xmx96m -Xss512k -XX:MaxMetaspaceSize=96m -XX:MaxDirectMemorySize=32m \
  -XX:-UsePerfData -cp /tmp Main </dev/null
rc=$?
case "$rc" in
  0) exit 0 ;;
  137|124) exit 13 ;;
  *) exit 12 ;;
esac
"""


def command(name):
    return WSL + [
        "run", "--name", name, "--rm", "-i", "--pull=never", "--network=none",
        "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--memory=320m", "--memory-swap=320m", "--cpus=1", "--pids-limit=72",
        "--ulimit", "nofile=128:128", "--ulimit", "fsize=1048576:1048576",
        "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=40m,mode=1777",
        "--user", "65534:65534", "--workdir", "/tmp", "--log-driver=none",
        "--entrypoint", "/bin/sh", IMAGE, "-c", SCRIPT,
    ]


def clean(text):
    # Use the UTF-16 length limit too, for the Java consumer.
    text = text.replace("\r\n", "\n").replace("\r", "\n").rstrip()
    return text.encode("utf-16-le", "replace")[:LIMIT * 2].decode("utf-16-le", "ignore")


def result(status, output, started):
    return dict(status=status, output=clean(output), ms=round((time.monotonic() - started) * 1000))


def _cleanup(name):
    try:
        subprocess.run(WSL + ["rm", "-f", name], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=5, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        pass


def run(source: str, expected: str) -> dict:
    started = time.monotonic()
    if not (isinstance(source, str) and 0 < len(source) <= 16000
            and isinstance(expected, str) and len(expected) <= 2000):
        return result("infra_error", "请求长度或格式不符合约定。", started)
    try:
        data = source.encode("utf-8")
        expected.encode("utf-8")
    except UnicodeError:
        return result("infra_error", "输入必须是有效的 UTF-8 文本。", started)
    name = "tl-check-" + uuid.uuid4().hex
    proc = subprocess.Popen(command(name), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, creationflags=NO_WINDOW)
    # Do not buffer an unbounded program output in subprocess.communicate.
    out, err = bytearray(), bytearray()
    too_large = threading.Event()

    def collect(pipe, buf):
        with pipe:
            while block := pipe.read(8192):
                if len(buf) + len(block) > 65536:
                    too_large.set()
                    return
                buf.extend(block)

    def write():
        try:
            with proc.stdin:
                proc.stdin.write(data)
        except OSError:
            pass

    tasks = [threading.Thread(target=collect, args=(proc.stdout, out), daemon=True),
             threading.Thread(target=collect, args=(proc.stderr, err), daemon=True),
             threading.Thread(target=write, daemon=True)]
    for t in tasks:
        t.start()
    while proc.poll() is None and time.monotonic() - started < TIMEOUT and not too_large.wait(.04):
        pass
    timed_out = proc.poll() is None
    if timed_out:
        proc.kill()
        _cleanup(name)
        proc.wait(timeout=2)
    for t in tasks:
        t.join(timeout=.5)
    if too_large.is_set():
        return result("runtime_error", "程序输出超过 64 KiB 的限制。", started)
    if timed_out or proc.returncode == 13:
        return result("timeout", "沙箱超时。编译限时 8 秒，运行限时 4 秒。", started)
    diagnostic = err.decode("utf-8", "replace").replace("\r\n", "\n")
    before, began, diagnostic = diagnostic.partition("\nTL_BEGIN\n")
    if not began or proc.returncode not in (0, 11, 12):
        return result("infra_error", "Docker 未能完成验证，请检查 TraceLensLab 和 JDK 镜像。", started)
    if proc.returncode == 11:
        return result("compile_error", diagnostic, started)
    stdout = out.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n").rstrip()
    if proc.returncode == 12:
        return result("runtime_error", diagnostic.partition("\nTL_RUN\n")[2] or stdout or "Java 非零退出。", started)
    target = expected.replace("\r\n", "\n").replace("\r", "\n").rstrip()
    if stdout != target:
        return result("mismatch", stdout, started)
    return result("passed", stdout, started)


def safe_file(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
            not (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def prepare(queue: Path):
    if not queue.is_absolute():
        raise ValueError("queue path must be absolute")
    for folder in reversed([queue, *queue.parents]):
        if not folder.exists():
            folder.mkdir(exist_ok=True)
        info = folder.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("refusing a linked queue directory")


def atomic(path, raw):
    if os.path.lexists(path) and not safe_file(path):
        raise ValueError("unsafe output")
    h, tmp = tempfile.mkstemp(prefix=".tl-", dir=path.parent)
    try:
        with os.fdopen(h, "wb") as f:
            f.write(raw)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def process(path: Path):
    match = REQUEST.fullmatch(path.name)
    if not match or not safe_file(path):
        return False
    target = path.with_name(match[1] + ".result.json")
    if os.path.lexists(target):
        if safe_file(target):
            path.unlink(missing_ok=True)
        return False
    start = time.monotonic()
    try:
        ident = path.lstat()
        with path.open("rb") as stream:
            # A producer may withdraw or replace a request before the open.
            if not os.path.samestat(ident, os.fstat(stream.fileno())) or not safe_file(path):
                return False
            raw = stream.read(130001)
        if len(raw) > 130000:
            raise ValueError("request too large")
        obj = json.loads(raw.decode("utf-8"))
        if not isinstance(obj, dict) or set(obj) != {"source", "expected"}:
            raise ValueError("invalid job")
        response = run(obj["source"], obj["expected"])
    except (ValueError, RecursionError, TypeError):
        response = result("infra_error", "请求格式无效。", start)
    except (OSError, subprocess.SubprocessError):
        response = result("infra_error", "无法启动或连接 Docker 执行器。", start)
    atomic(target, json.dumps(response, ensure_ascii=False).encode("utf-8"))
    path.unlink(missing_ok=True)
    return True


def serve(queue: Path):
    prepare(queue)
    if subprocess.run(WSL + ["image", "inspect", IMAGE], stdin=subprocess.DEVNULL,
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
                      creationflags=NO_WINDOW).returncode:
        raise RuntimeError("Start Docker in TraceLensLab and load the JDK 21 image")
    heartbeat = queue / "worker.heartbeat"
    stop_file = ROOT / "data" / "repair-worker.stop"
    done = threading.Event()

    def beat():
        while not done.is_set():
            atomic(heartbeat, str(os.getpid()).encode())
            done.wait(4)

    def created(path):
        try:
            return path.lstat().st_mtime_ns
        except FileNotFoundError:
            return 0

    pulse = threading.Thread(target=beat, daemon=True)
    pulse.start()
    try:
        while True:
            if queue == DEFAULT_QUEUE and safe_file(stop_file) and stop_file.read_text().strip() == str(os.getpid()):
                stop_file.unlink(missing_ok=True)
                return
            requests = [p for p in queue.glob("*.request.json") if REQUEST.fullmatch(p.name) and safe_file(p)]
            for req in sorted(requests, key=created):
                try:
                    if process(req):
                        break
                except (OSError, ValueError):
                    continue
            else:
                done.wait(.2)
    finally:
        done.set()
        pulse.join(timeout=1)
        if safe_file(heartbeat) and heartbeat.read_text() == str(os.getpid()):
            heartbeat.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--queue", type=Path, default=DEFAULT_QUEUE)
    serve(parser.parse_args().queue)
