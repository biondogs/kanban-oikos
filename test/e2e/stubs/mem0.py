"""Stub of a self-hosted mem0 server for the container test: what the mem0 plugin and a card record need.

Search ignores the query, so only the user id can hide a memory.
"""

import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

PROVIDER = "mem0"
# Every turn searches and adds by itself.
CARD_CALLS: list[str] = []
INSTALL = ""
KEY = "stub-mem0-key"
SCOPES = ("user_id", "agent_id", "run_id")


def configure(home: Path, url: str, own: str, boards: tuple[str, ...] = ()) -> None:
    """What `hermes memory setup` writes for a self-hosted server; for *boards* the user id moves to .env, as INSTALL.md asks."""
    settings = {"mode": "platform", "host": url, "agent_id": "hermes", "api_key": "", **({} if boards else {"user_id": own})}
    (home / "mem0.json").write_text(json.dumps(settings))
    env = home / ".env"
    kept = [line for line in (env.read_text().splitlines() if env.exists() else []) if not line.startswith("MEM0_")]
    env.write_text("\n".join([*kept, f"MEM0_API_KEY={KEY}", *([f"MEM0_USER_ID={own}"] if boards else [])]) + "\n")


class Stub:
    def __init__(self, port: int, root: Path):
        self.memories: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []
        self.lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", port), type("BoundHandler", (Handler,), {"stub": self}))
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()

    def traffic(self) -> list[tuple[str, str]]:
        with self.lock:
            return list(self.calls)

    def records(self, space: str) -> dict[str, str]:
        with self.lock:
            found = [m for m in self.memories.values() if m["user_id"] == space and m.get("run_id")]
        texts = {m["run_id"]: m["memory"] for m in found}
        if len(texts) != len(found):
            raise AssertionError(f"{space} holds more than one record of a card")
        return texts

    def answer(self, method: str, path: str, query: dict, body: dict) -> tuple[int, dict]:
        route, _, memory_id = path.strip("/").partition("/")
        if (method, route) == ("POST", "search"):
            self.calls.append(("read", body["filters"]["user_id"]))
            return 200, {"results": [{**m, "score": 0.9} for m in self._find(body["filters"])[:body["top_k"]]]}
        if route != "memories":
            return 404, {"detail": "Not Found"}
        if memory_id:
            return self._change(method, memory_id, body)
        if method == "GET":
            return 200, {"results": self._find(query)[:int(query.get("top_k", 20))]}
        return self._add(body)

    def _find(self, wanted: dict) -> list[dict]:
        return [m for m in self.memories.values() if all(m.get(k) == wanted[k] for k in SCOPES if k in wanted)]

    def _add(self, body: dict) -> tuple[int, dict]:
        if not body.get("run_id"):
            self.calls.append(("write", body["user_id"]))
        added = []
        for message in body["messages"]:
            text = message["content"] if body.get("infer") is False else f"extracted: {message['content']}"
            memory = {"id": str(uuid.uuid4()), "memory": text, "metadata": body.get("metadata") or {},
                      **{k: body[k] for k in SCOPES if body.get(k)}}
            self.memories[memory["id"]] = memory
            added.append({"id": memory["id"], "memory": text, "event": "ADD"})
        return 200, {"results": added}

    def _change(self, method: str, memory_id: str, body: dict) -> tuple[int, dict]:
        memory = self.memories.get(memory_id)
        if memory is None:
            return 404, {"detail": "Memory not found"}
        if not memory.get("run_id"):
            self.calls.append(("read" if method == "GET" else "write", memory["user_id"]))
        if method == "GET":
            return 200, memory
        if method == "DELETE":
            del self.memories[memory_id]
            return 200, {"message": "Memory deleted successfully"}
        memory["memory"] = body["text"]
        memory["metadata"] = {**memory["metadata"], **(body.get("metadata") or {})}
        return 200, {"message": "Memory updated successfully!"}


class Handler(BaseHTTPRequestHandler):
    stub: Stub

    def log_message(self, *args):
        pass

    def _handle(self):
        url = urlsplit(self.path)
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.headers.get("X-API-Key") != KEY:
            status, answer = 401, {"detail": "Invalid API key."}
        else:
            with self.stub.lock:
                status, answer = self.stub.answer(self.command, unquote(url.path), dict(parse_qsl(url.query)),
                                                  json.loads(raw) if raw else {})
        data = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_DELETE = _handle
