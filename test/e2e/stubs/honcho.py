"""A Honcho v3 server in memory: what the honcho plugin 1.3 and our card records call, answered as the real server does.

A write creates its workspace, session and peers; nothing is ever replaced; a conclusion needs its session and peers to
exist. Simpler than the real one: search is by word, and there is no reasoning and no check of the key.
"""

import email
import itertools
import json
import re
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

PROVIDER = "honcho"
# The model sees a memory provider's tools directly. Every turn is written without a call, and Honcho refuses
# honcho_conclude in a worker, whose card counts as another bot's message.
CARD_CALLS = ['CALL honcho_search {"query": "card"}']
# Installing leaves out the honcho-ai package; enabling the plugin of the active memory provider brings it.
INSTALL = ("HERMES_HOME={profile_home} hermes config set memory.provider honcho"
           " && HERMES_HOME={profile_home} hermes plugins enable honcho")
KEY = "stub-honcho-key"
NAME = re.compile(r"[a-zA-Z0-9_-]{1,512}")


def configure(home: Path, url: str, own: str, boards: tuple[str, ...] = ()) -> None:
    """A self-hosted server with the key in .env, and the block per board, as INSTALL.md asks."""
    env = home / ".env"
    kept = [line for line in (env.read_text().splitlines() if env.exists() else []) if not line.startswith("HONCHO_")]
    env.write_text("\n".join([*kept, f"HONCHO_API_KEY={KEY}", ""]))
    host = f"hermes_{home.name}" if home.parent.name == "profiles" else "hermes"
    block = {"schemaVersion": 2, "workspace": own, "baseUrl": url, "aiPeer": "hermes", "enabled": True,
             "peerName": "owner"}
    (home / "honcho.json").write_text(json.dumps({"hosts": {
        host: block, **{board: {**block, "workspace": board, "memoryFilesUploaded": "no"} for board in boards}}}))


class Stub:
    def __init__(self, port: int, root: Path):
        self.workspaces: dict[str, Workspace] = {}
        self.calls: list[tuple[str, str, str]] = []  # (user agent, "read" | "write", workspace)
        self.lock = threading.Lock()
        server = ThreadingHTTPServer(("127.0.0.1", port), type("Bound", (Handler,), {"stub": self}))
        server.daemon_threads = True
        self.url = f"http://127.0.0.1:{server.server_address[1]}"
        threading.Thread(target=server.serve_forever, daemon=True).start()

    def traffic(self) -> list[tuple[str, str]]:
        with self.lock:
            return [(kind, space) for agent, kind, space in self.calls if agent != "kanban-oikos"]

    def records(self, space: str) -> dict[str, str]:
        with self.lock:
            found = self.workspaces.get(space) or Workspace(space)
            documents = {name: s["metadata"].get("document_id") for name, s in found.sessions.items()}
            return {documents[c["session_id"]]: c["content"] for c in found.conclusions if documents.get(c["session_id"])}


class Refused(Exception):
    """(status, detail)"""


class Workspace:
    def __init__(self, name):
        self.name, self.ids = name, itertools.count(1)
        self.peers, self.sessions, self.cards = {}, {}, {}
        self.messages, self.conclusions = [], []

    def new(self, **fields):
        return {"id": f"{self.name[:20]}-{next(self.ids)}", "workspace_id": self.name, "metadata": {},
                "created_at": datetime.now(UTC).isoformat(), **fields}

    def named(self, store, name, **fields):
        """(object, whether it is new)"""
        known = name in store
        if not known:
            store[name] = self.new(id=checked(name), configuration={}, **fields)
        return store[name], not known

    def session(self, name, body):
        found, created = self.named(self.sessions, name, is_active=True)
        found.update({k: body[k] for k in ("metadata", "configuration") if body.get(k) is not None})
        for peer in body.get("peers") or {}:
            self.named(self.peers, peer)
        return found, created

    def answer(self, method, path, body):
        """(status, JSON) of a request below /v3/workspaces/<name>."""
        match method, *path:
            case "POST", "peers":
                found, created = self.named(self.peers, body.get("id"))
                return 201 if created else 200, found
            case "PUT", "peers", peer, "card":
                self.cards[peer] = body["peer_card"]
                return 200, {"peer_card": self.cards[peer]}
            case "GET", "peers", peer, "card":
                return 200, {"peer_card": self.cards.get(peer)}
            case ("POST", "chat") | ("POST", "peers", _, "chat"):
                return 200, {"content": "stub answer"}
            case ("POST", "search") | ("POST", "peers", _, "search"):
                words = body["query"].lower().split()
                return 200, [m for m in self.messages if any(w in m["content"].lower() for w in words)]
            case "POST", "sessions":
                found, created = self.session(body.get("id"), body)
                return 201 if created else 200, found
            case "POST", "sessions", session, "peers":
                return 200, self.session(session, {"peers": body})[0]
            case "POST", "sessions", session, "messages":
                return 201, self.add_messages(session, body["messages"])
            case "POST", "sessions", session, "messages", "upload":
                return 201, self.add_messages(session, [{"content": body["file"], "peer_id": body["peer_id"]}])
            case "POST", "sessions", session, "messages", "list":
                return 200, page([m for m in self.messages if m["session_id"] == session])
            case "POST", "conclusions":
                return 201, self.add_conclusions(body["conclusions"])
            case "POST", "conclusions", "list":
                filters = body.get("filters") or {}
                return 200, page([c for c in reversed(self.conclusions) if all(c.get(k) == v for k, v in filters.items())])
            case "DELETE", "conclusions", conclusion:
                kept = [c for c in self.conclusions if c["id"] != conclusion]
                if len(kept) == len(self.conclusions):
                    raise Refused(404, "Conclusion not found")
                self.conclusions = kept
                return 204, None
        raise Refused(404, f"the stub does not know {method} {'/'.join(path)}")

    def add_messages(self, session, messages):
        self.session(session, {"peers": {m["peer_id"]: {} for m in messages}})
        added = [self.new(content=m["content"], peer_id=m["peer_id"], session_id=session, token_count=1) for m in messages]
        self.messages += added
        return added

    def add_conclusions(self, conclusions):
        for c in conclusions:
            if c.get("session_id") and c["session_id"] not in self.sessions:
                raise Refused(404, "Session not found")
            if not {c["observer_id"], c["observed_id"]} <= self.peers.keys():
                raise Refused(404, "Peer not found")
        added = [self.new(content=c["content"], observer_id=c["observer_id"], observed_id=c["observed_id"],
                          session_id=c.get("session_id"), level="explicit") for c in conclusions]
        self.conclusions += added
        return added


def checked(name):
    if not NAME.fullmatch(name or ""):
        raise Refused(422, "String should match pattern '^[a-zA-Z0-9_-]+$'")
    return name


def page(items):
    return {"items": items, "total": len(items), "page": 1, "size": 100, "pages": 1}


class Handler(BaseHTTPRequestHandler):
    stub: Stub
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _handle(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = self._form(raw) if "multipart" in self.headers.get("Content-Type", "") else json.loads(raw or b"{}")
        path = [unquote(p) for p in urlsplit(self.path).path.strip("/").split("/")]
        with self.stub.lock:
            try:
                status, answer = self._answer(path, body)
            except Refused as refusal:
                status, answer = refusal.args[0], {"detail": refusal.args[1]}
            data = b"" if status == 204 else json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_DELETE = _handle

    def _form(self, raw):
        head = f"Content-Type: {self.headers['Content-Type']}\r\n\r\n".encode()
        return {part.get_param("name", header="Content-Disposition"): part.get_payload(decode=True).decode()
                for part in email.message_from_bytes(head + raw).get_payload()}

    def _answer(self, path, body):
        if path[:2] != ["v3", "workspaces"]:
            return 200, {"status": "ok"}
        known = self.stub.workspaces
        if path[2:] == ["list"]:
            wanted = (body.get("filters") or {}).get("id")
            return 200, page([{"id": name} for name in known if wanted in (None, name)])
        name, rest = checked(path[2] if path[2:] else body.get("id")), path[3:]
        read = self.command == "GET" or rest[-1:] in (["list"], ["search"], ["chat"])
        self.stub.calls.append((self.headers.get("User-Agent", ""), "read" if read else "write", name))
        if read and name not in known:
            return Workspace(name).answer(self.command, rest, body)  # asking creates nothing
        created = name not in known
        space = known.setdefault(name, Workspace(name))
        return space.answer(self.command, rest, body) if rest else (
            201 if created else 200, space.new(id=name, configuration={}))
