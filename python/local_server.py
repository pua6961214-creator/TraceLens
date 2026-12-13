"""Local launcher. A checkout-private token stops only the process that created it."""
import json
import os
import secrets
import threading
from pathlib import Path

import uvicorn

from app import app, ROOT


def main():
    state = ROOT / "data"
    state.mkdir(exist_ok=True)
    token = secrets.token_hex(16)
    path = state / "python-api.json"
    flag = state / ("stop-" + token)
    port = int(os.environ.get("TL_PORT", "8887"))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, timeout_graceful_shutdown=5))

    def monitor():
        while not flag.exists() and not server.should_exit:
            threading.Event().wait(.3)
        server.should_exit = True

    entry = json.dumps(dict(pid=os.getpid(), token=token, port=port))
    tmp = state / (token + ".tmp")
    tmp.write_text(entry, encoding="ascii")
    tmp.replace(path)
    threading.Thread(target=monitor, daemon=True).start()
    try:
        server.run()
    finally:
        if path.exists() and path.read_text(encoding="ascii") == entry:
            path.unlink(missing_ok=True)
        flag.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
