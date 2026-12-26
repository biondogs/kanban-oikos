"""Test double of an OpenViking server in "trusted" mode, for the real Hermes plugin 3.0.2 and its Node bridge."""

import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

PROVIDER = "openviking"
# The plugin recalls before and captures after every turn. Its tools come from an MCP server, which this double does not have.
CARD_CALLS: list[str] = []
# Without a terminal `hermes plugins install` leaves out the Node bridge, and then the plugin neither recalls nor captures.
INSTALL = """export PATH="$(ls -d "$HOME"/.hermes/tools/node-*/bin | head -1):$PATH"
cd {profile_home}/plugins/openviking
npm install --no-audit --no-fund"""

KEY = "stub-openviking-root-key"
RECORDS = "/memories/kanban/"


class Stub:
    """Keeps files per account. Without the root key every call but /health is refused."""

    def __init__(self, port: int, root: Path):
        self.files: dict[tuple[str, str], str] = {}  # (account, uri) -> text
        self.calls: list[tuple[str, str]] = []
        self.lock = threading.Lock()
        handler = type("BoundHandler", (Handler,), {"stub": self})
        self.server = ThreadingHTTPServer(("127.0.0.1", port), handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()

    def traffic(self) -> list[tuple[str, str]]:
        return list(self.calls)

    def records(self, space: str) -> dict[str, str]:
        with self.lock:
            return {uri.split(RECORDS, 1)[1].removesuffix(".md"): text
                    for (account, uri), text in self.files.items() if account == space and RECORDS in uri}


class Handler(BaseHTTPRequestHandler):
    stub: Stub

    def log_message(self, *args):
        pass

    def _reply(self, result, status=200, error=None, **top):
        data = json.dumps({"status": "error" if error else "ok", "result": result, "error": error, **top}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _handle(self):
        url = urlsplit(self.path)
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = json.loads(raw) if raw else {}
        if url.path == "/health":
            return self._reply(None, healthy=True, version="0.5.10", auth_mode="trusted")
        # The plugin sends both headers, its Node bridge only the second.
        if KEY not in (self.headers.get("X-API-Key"), self.headers.get("Authorization", "").removeprefix("Bearer ")):
            return self._reply(None, 401, {"code": "UNAUTHENTICATED", "message": "Invalid API Key"})
        account, user = self.headers.get("X-OpenViking-Account"), self.headers.get("X-OpenViking-User")
        if not account or not user:
            message = "Trusted mode requests must include X-OpenViking-Account and X-OpenViking-User."
            return self._reply(None, 400, {"code": "INVALID_ARGUMENT", "message": message})
        uri = body.get("uri") or parse_qs(url.query).get("uri", [""])[0]
        with self.stub.lock:
            return self._route(url.path, uri, body, account, user)

    do_GET = do_POST = do_PATCH = do_DELETE = _handle

    def _route(self, path, uri, body, account, user):
        files, calls = self.stub.files, self.stub.calls
        if path == "/api/v1/system/status":
            return self._reply({"initialized": True, "user": user})
        if path == "/api/v1/content/write":
            if RECORDS not in uri:
                calls.append(("write", account))
            files[account, uri] = body["content"].strip()
            return self._reply({"uri": uri, "mode": body.get("mode"), "content_updated": True})
        if path == "/api/v1/content/read":
            calls.append(("read", account))
            if (account, uri) not in files:
                return self._reply(None, 404, {"code": "NOT_FOUND", "message": "File not found"})
            return self._reply(files[account, uri])
        if path.startswith("/api/v1/search/"):
            calls.append(("read", account))
            found = {u: text for (a, u), text in files.items() if a == account and u.startswith(f"viking://user/{user}/")}
            entries = [{"uri": u, "category": "memory", "score": 0.9, "text": text} for u, text in found.items()]
            return self._reply({"rendered": "\n".join(found.values()), "entries": entries, "stats": {}})
        if path.startswith("/api/v1/fs/"):
            return self._reply([])
        if path == "/api/v1/skills":
            return self._reply({"skills": [], "total": 0})
        if path.startswith("/api/v1/sessions/"):
            session, _, action = path.removeprefix("/api/v1/sessions/").partition("/")
            if action.startswith("messages"):
                calls.append(("write", account))
            return self._reply({"session_id": session, "status": "accepted", "message_count": 1, "added": 1})
        return self._reply(None, 404, {"code": "NOT_FOUND", "message": f"the double has no {self.command} {path}"})


def configure(home: Path, url: str, own: str, boards: tuple[str, ...] = ()) -> None:
    """As the wizard saves a root key by default: in a named ovcli.conf that the profile is linked to.

    A user key, its first choice, cannot be sent to a board's space. Without *boards*, .env also names the account, which
    INSTALL.md asks to remove.
    """
    env = home / ".env"
    kept = [line for line in (env.read_text().splitlines() if env.exists() else []) if not line.startswith("OPENVIKING_ACCOUNT=")]
    env.write_text("\n".join([*kept, *([] if boards else [f"OPENVIKING_ACCOUNT={own}"]), ""]))
    path = Path.home() / ".openviking" / f"ovcli.conf.{own}"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"url": url, "api_key": KEY, "root_api_key": KEY, "account": own, "user": "default"}))
    for name, value in {"memory.provider": PROVIDER, "memory.openviking.use_ovcli_config": "true",
                        "memory.openviking.ovcli_config_path": str(path), "memory.openviking.recall_scope": "peer"}.items():
        subprocess.run(["hermes", "config", "set", name, value], env={**os.environ, "HERMES_HOME": str(home)},
                       check=True, capture_output=True, timeout=120)
