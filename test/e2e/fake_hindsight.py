"""A tiny Hindsight server that keeps what it is sent. It only tests live.py itself (run.sh selftest).

Usage: fake_hindsight.py KEY
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

KEY, banks = sys.argv[1], {}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def out(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)

    def go(self):
        u = urlsplit(self.path); q = {k: v[0] for k, v in parse_qs(u.query).items()}
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)); body = json.loads(raw) if raw else {}
        if u.path == "/version": return self.out(200, {"api_version": "fake"})
        if self.headers.get("Authorization") != f"Bearer {KEY}": return self.out(401, {"detail": "no"})
        base = "/v1/default/banks"
        if u.path == base: return self.out(200, {"banks": [{"bank_id": b} for b in banks if q.get("q", "") in b]})
        name, _, rest = u.path[len(base) + 1:].partition("/"); name = unquote(name)
        if (self.command, rest) == ("DELETE", ""): return self.out(200, {"success": bool(banks.pop(name, None))})
        if (self.command, rest) == ("POST", "memories"):
            for i in body["items"]: banks.setdefault(name, {})[i.get("document_id") or "x"] = i
            return self.out(200, {"success": True, "bank_id": name, "items_count": 1, "async": True, "operation_id": "00000000-0000-4000-8000-000000000000"})
        docs = banks.get(name, {})
        if rest == "memories/recall": return self.out(200, {"results": [{"id": "1", "text": i["content"]} for i in docs.values() if "K-42" in str(i["content"])]})
        if rest == "operations": return self.out(200, {"operations": [{"status": "completed"}]})
        if rest == "documents": return self.out(200, {"total": sum(q.get("q", "") in d for d in docs)})
        if rest == "memories/list": return self.out(200, {"items": [{"text": docs[q["document_id"]]["content"]}]})
        if rest.startswith("documents/"):
            i = docs.get(unquote(rest[10:]))
            return self.out(200, {"original_text": i["content"], "tags": i["tags"]}) if i else self.out(404, {})
        return self.out(200, {"status": "completed"})

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = go


ThreadingHTTPServer(("127.0.0.1", 8888), H).serve_forever()
