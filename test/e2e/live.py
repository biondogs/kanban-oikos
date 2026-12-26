"""The end-to-end scenario of e2e.py against a real Hindsight server, plus checks of what the server then holds.

Usage: live.py true|false|standalone, with HINDSIGHT_URL set and the key in /run/secrets/hindsight_key. See run.sh qc.
The agents' model stays a stub. Every Hindsight request goes through a relay in this container that records the bank and
forwards the request unchanged. The relay refuses every bank that lacks this run's prefix, and the run deletes its banks
at the end (KEEP_BANKS=1 keeps them).
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

import e2e
import harness
import stub_server
from harness import check, create_card, hermes

UPSTREAM = os.environ["HINDSIGHT_URL"].rstrip("/")
KEY = Path("/run/secrets/hindsight_key").read_text(encoding="utf-8").strip()
PREFIX = f"{os.environ.get('BANK_PREFIX') or 'oikos-qc'}-{time.strftime('%m%d-%H%M%S')}-{sys.argv[1]}-"
BANKS = stub_server.BANKS
WAIT = 240


def forward(method, path, raw=None, headers=None):
    request = urllib.request.Request(UPSTREAM + path, data=raw or None, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=60) as answer:
            return answer.status, answer.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def bank_of(path):
    return unquote(path[len(BANKS) + 1:].partition("/")[0]) if path.startswith(BANKS + "/") else ""


def allowed(method, target):
    url = urlsplit(target)
    if bank := bank_of(url.path):
        return bank.startswith(PREFIX)
    if url.path == BANKS:  # listing: only this run's banks
        return method == "GET" and parse_qs(url.query).get("q", [""])[0].startswith(PREFIX)
    return method == "GET" and url.path in ("/health", "/version")


class Relay(stub_server.Handler):
    def _relay(self):
        url = urlsplit(self.path)
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = json.loads(raw) if raw else {}
        if url.path.endswith("/chat/completions"):
            return self._chat(body)
        if url.path.endswith("/models"):
            return self._reply(200, {"object": "list", "data": [{"id": "stub", "object": "model", "context_length": 200000}]})
        if not url.path.startswith(("/v1/default", "/health", "/version")):
            return self._reply(200, {"status": "ok"})  # a lookup on the stub model server
        if not allowed(self.command, self.path):
            print(f"REFUSED by the relay: {self.command} {url.path}", flush=True)
            return self._reply(403, {"detail": "refused by the QC relay"})
        keep = {k: v for k, v in self.headers.items() if k.lower() in ("authorization", "content-type", "user-agent", "accept")}
        status, data = forward(self.command, self.path, raw, keep)
        if not url.path.startswith(BANKS):
            return self._reply(status, data)
        rest = url.path[len(BANKS) + 1:].partition("/")[2]
        op = {("POST", "memories"): "retain", ("POST", "memories/recall"): "recall"}.get((self.command, rest), f"{self.command} {rest}")
        # Never keep the key: failed checks print these entries.
        self.server.record({"op": op, "bank": bank_of(url.path), "body": body, "status": status,
                            "auth_ok": self.headers.get("Authorization") == f"Bearer {KEY}"})
        return self._reply(status, data)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _relay


def api(method, path, body=None):
    if not allowed(method, path):
        raise RuntimeError(f"refused: {method} {path}")
    status, data = forward(method, path, None if body is None else json.dumps(body).encode(),
                           {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
    try:
        return status, json.loads(data)
    except ValueError:
        return status, {}


def in_bank(bank, rest=""):
    return f"{BANKS}/{quote(bank, safe='')}{rest}"


def until(what, probe):
    deadline = time.monotonic() + WAIT
    while True:
        value = probe()
        if value or time.monotonic() > deadline:
            if not value:
                print(f"gave up waiting for {what}", flush=True)
            return value
        time.sleep(2)


def document(bank, document_id, containing):
    def probe():
        status, doc = api("GET", in_bank(bank, f"/documents/{quote(document_id, safe='')}"))
        return doc if status == 200 and containing in (doc.get("original_text") or "") else None
    return until(f"{document_id} with {containing!r}", probe)


def settled(bank):
    """Every operation of the bank, once none is still running."""
    def probe():
        status, answer = api("GET", in_bank(bank, "/operations?limit=100"))
        ops = answer.get("operations", [])
        return ops if status == 200 and ops and all(o.get("status") in ("completed", "failed", "cancelled") for o in ops) else None
    return until(f"operations of {bank}", probe) or []


def live_checks(target):
    server = target.server
    hindsight = [c for c in server.calls if c["bank"]]
    check(hindsight and all(c["auth_ok"] for c in hindsight), "every request carried the key")
    bad = sorted({(c["op"], c["status"]) for c in hindsight if c["status"] >= 400 and c["status"] != 404})
    check(not bad, "the server refused no request", bad)

    alpha, beta = target.boards()["alpha"], target.boards()["beta"]
    for bank in (alpha, beta):
        sent = {i["document_id"]: i for c in server.saves() if c["bank"] == bank for i in c["body"]["items"]
                if str(i.get("document_id", "")).startswith("kanban:")}
        check(len(sent) >= len(harness.AGENTS), f"{bank}: every agent's card was sent", sorted(sent))
        for document_id, item in sent.items():
            doc = document(bank, document_id, "Outcome: completed")
            check(doc and doc["original_text"] == item["content"] and set(doc["tags"]) == set(item["tags"]),
                  f"{bank}: the server holds {document_id} with its text and tags", doc)

    task_id = create_card("alpha", "Repair pump P-7", "--body", "Pump P-7 in the QC test lab leaks.")
    doc_id = f"kanban:alpha:{task_id}"
    hermes("kanban", "--board", "alpha", "block", task_id, "Waiting for the zirconium gasket from supplier Quillfeather.")
    check(document(alpha, doc_id, "Quillfeather"), "a blocked card is stored")
    settled(alpha)
    hermes("kanban", "--board", "alpha", "unblock", task_id)
    hermes("kanban", "--board", "alpha", "complete", task_id, "--summary",
           "Pump P-7 was repaired by fitting seal K-42. It no longer leaks.")
    doc = document(alpha, doc_id, "seal K-42")
    check(doc and "Quillfeather" not in doc["original_text"], "the completed card replaced the blocked record", doc)

    for bank in (alpha, beta):
        ops = settled(bank)
        states = sorted({o.get("status") for o in ops})
        check(states == ["completed"], f"{bank}: the server processed every record", states)
    status, listed = api("GET", in_bank(alpha, "/documents?" + urlencode({"q": doc_id})))
    check(listed.get("total") == 1, "that card is one document", listed.get("total"))
    status, units = api("GET", in_bank(alpha, "/memories/list?" + urlencode({"document_id": doc_id, "limit": 100})))
    texts = [u.get("text", "") for u in units.get("items", [])]
    check(texts and not any("Quillfeather" in t for t in texts), "no memory of the old blocked record is left", texts)

    question = {"query": "Which seal was fitted to repair pump P-7?"}
    status, found = api("POST", in_bank(alpha, "/memories/recall"), question)
    check(any("K-42" in r["text"] for r in found.get("results", [])), "recall from the alpha bank finds the repair",
          [r["text"] for r in found.get("results", [])][:5])
    status, found = api("POST", in_bank(beta, "/memories/recall"), question)
    check(status == 200 and not any("K-42" in r["text"] for r in found.get("results", [])),
          "recall from the beta bank does not", [status, found])


def our_banks():
    status, answer = api("GET", f"{BANKS}?" + urlencode({"q": PREFIX, "limit": 1000}))
    if status != 200:
        raise RuntimeError(f"cannot list banks: HTTP {status}")
    return sorted(b["bank_id"] for b in answer["banks"] if b["bank_id"].startswith(PREFIX))


def main():
    mode = sys.argv[1]
    status, version = api("GET", "/version")
    print(f"server version {version.get('api_version')}, run prefix {PREFIX}", flush=True)
    if before := our_banks():
        sys.exit(f"banks with this prefix already exist: {before}")

    stub_server.Handler = Relay
    target = harness.Target(stub_server.StubServer(9911, "/tmp/memory-calls.jsonl"), key=KEY, prefix=PREFIX)
    try:
        e2e.scenario(target, mode)
        live_checks(target)
    except (Exception, SystemExit) as exc:  # the banks must go whatever happened
        check(False, "the run reached its end", f"{type(exc).__name__}: {exc}".replace(KEY, "<key>"))
    finally:
        made = our_banks()
        print("banks made:", made, flush=True)
        if os.environ.get("KEEP_BANKS") != "1":
            for bank in made:
                print("deleted", bank, "HTTP", api("DELETE", in_bank(bank))[0], flush=True)
            check(our_banks() == [], "the test banks are gone from the server", our_banks())
    harness.finish(f"{mode}, live")


if __name__ == "__main__":
    main()
