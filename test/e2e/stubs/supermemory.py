"""Test double of a supermemory server, for the container test and the unit tests. It answers like supermemory-server 0.0.9."""

import json
import re
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

PROVIDER = "supermemory"
# Every turn searches the memory before the model is called and stores the conversation after it.
CARD_CALLS: list[str] = []
# "plugins install" without a terminal skips the plugin's SDK. The first command with the provider selected finishes the
# plugin's Python environment, which needs a network.
INSTALL = ("(export HERMES_HOME={profile_home} && hermes plugins enable supermemory"
           " && hermes config set memory.provider supermemory && hermes kanban boards list)")

KEY = "stub-supermemory-key"
READS = {("POST", "search"), ("POST", "profile"), ("POST", "list"), ("GET", "document")}
WRITES = {("POST", "document"), ("PATCH", "document"), ("DELETE", "document"), ("DELETE", "memories")}


def configure(home: Path, url: str, own: str, boards: tuple[str, ...] = ()) -> None:
    """The setup wizard's files: the config panel's, and the key in .env.

    For a new setup the wizard chooses memory_scope "user", which appends the platform and the user to every namespace, the
    board's too. INSTALL.md asks for "shared" when the profile works *boards*; it also makes *own* the profile's space.
    """
    panel, env = home / "supermemory" / "config.json", home / ".env"
    panel.parent.mkdir(exist_ok=True)
    panel.write_text(json.dumps({"base_url": url, "memory_scope": "shared" if boards else "user", "namespace": own}))
    lines = env.read_text().splitlines() if env.exists() else []
    kept = [line for line in lines if not line.startswith("SUPERMEMORY_API_KEY=")]
    env.write_text("\n".join([*kept, f"SUPERMEMORY_API_KEY={KEY}", ""]))


class Stub:
    def __init__(self, port: int, root: Path):
        self.spaces: dict[str, dict[str, dict]] = {}  # {space: {id: document}}
        self.calls: list[tuple[str, str]] = []
        self.lock = threading.Lock()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), type("BoundHandler", (Handler,), {"stub": self}))
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, args=(0.01,), daemon=True).start()

    def traffic(self) -> list[tuple[str, str]]:
        with self.lock:
            return list(self.calls)

    def records(self, space: str) -> dict[str, str]:
        with self.lock:
            return {i: d["content"] for i, d in self.spaces.get(space, {}).items() if i.startswith("kanban:")}

    def note(self, method: str, space: str, what: str) -> None:
        kind = "read" if (method, what) in READS else "write" if (method, what) in WRITES else None
        if kind:
            self.calls.append((kind, space))

    def answer(self, method: str, space: str, rest: list[str], body: dict) -> tuple[int, dict | str]:
        if not re.fullmatch(r"[a-zA-Z0-9_:-]{1,100}", space):
            return 400, {"error": "Invalid namespace"}
        docs = self.spaces.get(space, {})
        match method, rest:
            case "GET", []:
                return (200, {"namespace": space}) if space in self.spaces else (404, {"error": "Namespace not found"})
            case "POST", ["document"]:
                doc_id = body.get("id") or uuid.uuid4().hex
                docs, old = self.spaces.setdefault(space, {}), docs.get(doc_id)
                content = f"{old['content']}\n\n---\n\n{body['content']}" if old else body["content"]
                docs[doc_id] = {"id": doc_id, "content": content, "metadata": body.get("metadata", {})}
                return 200, {"id": doc_id, "status": "queued"}
            case "PATCH", ["document", doc_id] if doc_id in docs:
                metadata = {**docs[doc_id]["metadata"], **body.get("metadata", {})}
                docs[doc_id] = {"id": doc_id, "content": body["content"], "metadata": metadata}
                return 200, {"id": doc_id, "status": "queued"}
            case "GET", ["document", doc_id] if doc_id in docs:
                return 200, docs[doc_id]
            case "DELETE", ["document"]:
                return 200, {"count": sum(docs.pop(i, None) is not None for i in body["ids"]), "errors": []}
            case "POST", ["search"]:
                words = body["query"].lower().split()
                # Records and conversations are found as chunks; the stub extracts no memories.
                hits = [] if body.get("searchMode") == "memories" else [
                    {"id": f"chunk-{d['id']}", "chunk": d["content"], "metadata": d["metadata"], "similarity": 0.9}
                    for d in docs.values() if any(word in d["content"].lower() for word in words)]
                return 200, {"results": hits[:body.get("limit", 10)], "searchTime": 1}
            case "POST", ["profile"]:
                return 200, ""  # markdown
            case "POST", ["list", "documents"]:
                return 200, {"documents": list(docs.values()), "pagination": {"currentPage": 1, "totalPages": 1}}
        return 404, {"error": "Not found"}


class Handler(BaseHTTPRequestHandler):
    stub: Stub

    def log_message(self, *args):
        pass

    def _handle(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        root, *parts = map(unquote, urlsplit(self.path).path.strip("/").split("/"))
        with self.stub.lock:
            if self.headers.get("Authorization") != f"Bearer {KEY}":
                status, answer = 401, {"error": "Unauthorized"}
            elif root != "ns" or not parts:
                status, answer = 404, {"error": "Not found"}
            else:
                space, *rest = parts
                if self.headers.get("x-sm-source") == "hermes":  # the plugin's mark; our card records have none
                    self.stub.note(self.command, space, rest[0] if rest else "")
                status, answer = self.stub.answer(self.command, space, rest, json.loads(raw) if raw else {})
        data = answer.encode() if isinstance(answer, str) else json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/markdown" if isinstance(answer, str) else "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PATCH = do_DELETE = _handle
