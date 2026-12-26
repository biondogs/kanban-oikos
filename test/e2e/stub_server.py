"""Stub of an OpenAI-style model and a Hindsight server on one port, logging every memory call.

Used by the unit tests (in process) and by the container test (`python3 stub_server.py PORT LOG`).
For a kanban worker the model calls the tools named in lines of the card like `CALL skill_view {"name": "x"}`, then
kanban_complete, and then answers in text.
"""

import json
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

BANKS = "/v1/default/banks"


class StubServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        """A client that gave up (the timeout tests) is not worth a traceback."""
        if not isinstance(sys.exception(), ConnectionError):
            super().handle_error(request, client_address)

    def __init__(self, port=0, log_path=None, banks=()):
        super().__init__(("127.0.0.1", port), Handler)
        self.url = f"http://127.0.0.1:{self.server_address[1]}"
        self.log_path = log_path
        self.banks = set(banks)
        self.calls = []
        self.prompts = []  # every request to the model: its messages and its tools, each as JSON text
        self.mode = "ok"  # ok | unauthorized | error | rejected | bad_json | refused | redirect | hang | trickle
        self.release = threading.Event()
        self.abandoned = threading.Event()  # trickle: the client hung up before the answer was complete
        self._lock = threading.Lock()

    def record(self, call):
        with self._lock:
            self.calls.append(call)
            if self.log_path:
                with open(self.log_path, "a", encoding="utf-8") as log:
                    log.write(json.dumps(call) + "\n")

    def saves(self):
        return [c for c in self.calls if c["op"] == "retain"]


class Handler(BaseHTTPRequestHandler):
    server: StubServer

    def log_message(self, *args):
        pass

    def _reply(self, status, body, content_type="application/json", headers=()):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def _handle(self):
        url = urlsplit(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        body = json.loads(raw) if raw else {}
        if url.path.endswith("/chat/completions"):
            return self._chat(body)
        if url.path.endswith("/models"):
            return self._reply(200, {"object": "list", "data": [{"id": "stub", "object": "model", "context_length": 200000}]})
        if url.path == BANKS or url.path.startswith(BANKS + "/"):
            return self._hindsight(url, body)
        return self._reply(200, {"status": "ok", "version": "1.2.1"})

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _handle

    def _hindsight(self, url, body):
        raw_bank, _, rest = url.path[len(BANKS) + 1:].partition("/")
        bank = unquote(raw_bank)
        op = {("POST", "memories"): "retain", ("POST", "memories/recall"): "recall"}.get(
            (self.command, rest), f"{self.command} {rest}".strip())
        self.server.record({"op": op, "bank": bank, "raw_bank": raw_bank, "body": body,
                            "auth": self.headers.get("Authorization")})
        mode = self.server.mode
        if mode == "hang":
            self.server.release.wait(30)
            return None
        if mode == "trickle":
            self.send_response(200)
            length = 200
            self.send_header("Content-Length", str(length))
            self.end_headers()
            try:
                for _ in range(length):
                    self.wfile.write(b" ")
                    self.wfile.flush()
                    if self.server.release.wait(0.05):
                        break
            except ConnectionError:
                self.server.abandoned.set()
            return None
        if mode == "redirect":
            return self._reply(302, {}, headers=[("Location", f"{self.server.url}/elsewhere")])
        failure = {"unauthorized": 401, "error": 500, "rejected": 422}.get(mode)
        if failure:
            return self._reply(failure, {"detail": "stub says no"})
        if mode == "bad_json":
            return self._reply(200, b"<html>not json")
        if mode == "refused":
            return self._reply(200, {"success": False})
        if not bank:
            query = parse_qs(url.query).get("q", [""])[0]
            found = [{"bank_id": b} for b in sorted(self.server.banks) if query in b]
            return self._reply(200, {"banks": found, "total": len(found), "limit": 100, "offset": 0})
        if op == "retain":
            items = body.get("items", [])
            return self._reply(200, {"success": True, "bank_id": bank, "items_count": len(items), "async": True,
                                     "operation_id": "00000000-0000-4000-8000-000000000000"})
        if op == "recall":
            return self._reply(200, {"results": []})
        return self._reply(200, {"bank_id": bank, "items": [], "total": 0})

    def _chat(self, body):
        names = {t["function"]["name"] for t in body.get("tools") or []}
        messages = body.get("messages") or []
        self.server.prompts.append((json.dumps(messages, ensure_ascii=False), json.dumps(body.get("tools") or [])))
        done = sum(m.get("role") == "tool" for m in messages)
        last_user = next((str(m.get("content")) for m in reversed(messages) if m.get("role") == "user"), "")
        steps = []
        if "work kanban task" in last_user:
            task_id = last_user.split("work kanban task", 1)[1].split()[0]
            steps = [*dict.fromkeys(re.findall(r"^\s*CALL (\w+) (\{.*\})\s*$", last_user, re.MULTILINE)),
                     ("kanban_complete", json.dumps({"summary": f"stub summary for {task_id}"}))]
        if done < len(steps) and steps[done][0] in names:
            name, arguments = steps[done]
            delta = {"role": "assistant", "content": None, "tool_calls": [{
                "index": 0, "id": f"call_{done + 1}", "type": "function", "function": {"name": name, "arguments": arguments}}]}
            finish = "tool_calls"
        else:
            delta, finish = {"role": "assistant", "content": "All done."}, "stop"
        base = {"id": "stub", "created": int(time.time()), "model": "stub"}
        usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
        if not body.get("stream"):
            return self._reply(200, {**base, "object": "chat.completion", "usage": usage,
                                     "choices": [{"index": 0, "message": delta, "finish_reason": finish}]})
        chunks = [
            {**base, "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
            {**base, "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
            {**base, "object": "chat.completion.chunk", "choices": [], "usage": usage},
        ]
        text = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        return self._reply(200, text.encode(), "text/event-stream")


if __name__ == "__main__":
    StubServer(int(sys.argv[1]), sys.argv[2], sys.argv[3:]).serve_forever()
