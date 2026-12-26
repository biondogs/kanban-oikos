"""End-to-end test: real dispatched workers with a stub model and a Hindsight server.

Usage: e2e.py true|false|standalone, in the image of ./Dockerfile and without a network: the server is the stub.
live.py runs the same scenario against a real server. run.sh starts both.

true and false are gateway.multiplex_profiles. Hermes 1.1.1 has retired false: the gateway rewrites it to true and
serves every profile. "standalone" (gateway.standalone in the named profiles) is what still gives each its own gateway.
"""

import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from stub_server import StubServer

ROOT = Path.home() / ".hermes"
REPO = Path("/work/repo")
BOARDS = {"alpha": "bank-alpha", "free": None, "beta": "bank-beta"}
AGENTS = {
    "default": {},
    "quiet": {"auto_retain": False},
    "reviewer": {"memory_mode": "context", "retain_kanban": False},
    "other": {},
}
# This agent's memory provider is not Hindsight; its hindsight/config.json only tells the plugin where to save cards.
OTHER_PROVIDER = "other"
CARD_TIMEOUT = 150
BANK_LINE = re.compile(r"Hindsight initialized: .*?\bbank=(\S+) \(from")
CHOICE_LINE = re.compile(r"kanban-oikos: board '(\S+)' uses bank '(\S+)'")

failures = []


@dataclass(frozen=True)
class Target:
    """The Hindsight server of a run. Every bank of the run starts with *prefix*."""

    server: StubServer
    key: str = "stub-hindsight-key"
    prefix: str = ""

    def boards(self):
        return {board: bank and self.prefix + bank for board, bank in BOARDS.items()}

    def own(self, agent):
        return f"{self.prefix}own-{agent}"


def check(ok, what, detail: object = ""):
    print(f"{'PASS' if ok else 'FAIL'}  {what}{'' if ok else f'  -- {detail}'}", flush=True)
    if not ok:
        failures.append(what)


def run(*args, ok=(0,)):
    done = subprocess.run(args, capture_output=True, text=True, timeout=120)
    if done.returncode not in ok:
        sys.exit(f"{' '.join(args)} exited {done.returncode}\n{done.stdout}\n{done.stderr}")
    return done.stdout


def hermes(*args, **kwargs):
    return run("hermes", *args, **kwargs)


def home(agent):
    return ROOT if agent == "default" else ROOT / "profiles" / agent


class LogTail:
    """What an agent's log gained since the last read."""

    def __init__(self, agent):
        self.path = home(agent) / "logs" / "agent.log"
        self.offset = self.path.stat().st_size if self.path.exists() else 0

    def read(self):
        with open(self.path, encoding="utf-8", errors="replace") as log:
            log.seek(self.offset)
            return log.read()


def wait_until_done(board, ids):
    deadline = time.monotonic() + CARD_TIMEOUT
    while True:
        hermes("kanban", "--board", board, "dispatch")
        cards = {c["id"]: c["status"] for c in json.loads(hermes("kanban", "--board", board, "list", "--json"))}
        if all(cards.get(i) == "done" for i in ids):
            return
        if time.monotonic() > deadline or "blocked" in cards.values():
            for i in ids:
                print(hermes("kanban", "--board", board, "log", i, ok=(0, 1)))
            sys.exit(f"cards of {board} did not finish: {cards}")
        time.sleep(1)


def wait_until_workers_exit():
    """A worker outlives its card for a last model turn; its memory calls belong to its own board."""
    deadline = time.monotonic() + CARD_TIMEOUT
    while any(b"managed_worker" in command for command, _ in processes()):
        if time.monotonic() > deadline:
            sys.exit("a worker did not exit")
        time.sleep(0.2)


def processes():
    """(command line, environment) of every process."""
    for process in Path("/proc").glob("[0-9]*"):
        try:
            yield (process / "cmdline").read_bytes(), (process / "environ").read_bytes().split(b"\0")
        except OSError:  # it ended meanwhile
            continue


def gateways():
    """The profiles that have a gateway process of their own."""
    found = set()
    for command, env in processes():
        if b"hermes_cli.main\0" in command and b"gateway\0run\0" in command:
            found |= {agent for agent in AGENTS if f"HERMES_HOME={home(agent)}".encode() in env}
    return found


def configure_hindsight(target, agent, url=None):
    config = home(agent) / "hindsight" / "config.json"
    config.parent.mkdir(exist_ok=True)
    config.write_text(json.dumps({"mode": "local_external", "api_url": url or target.server.url, "api_key": target.key,
                                  "bank_id": target.own(agent), **AGENTS[agent]}))


def create_card(board, title, *args):
    card = json.loads(hermes("kanban", "--board", board, "create", title, *args, "--json"))
    return card.get("id") or card["task_id"]


def records(server, task_id):
    return [c for c in server.saves() if c["body"]["items"][0].get("document_id", "").endswith(f":{task_id}")]


def set_up(target, mode):
    threading.Thread(target=target.server.serve_forever, daemon=True).start()
    if mode == "standalone":
        for agent in AGENTS.keys() - {"default"}:
            hermes("-p", agent, "config", "set", "gateway.standalone", "true")
    else:
        hermes("config", "set", "gateway.multiplex_profiles", mode)
    for agent in AGENTS:
        configure_hindsight(target, agent)
    REPO.mkdir(parents=True)
    run("git", "init", "-q", str(REPO))
    hermes("kanban", "init")
    for board, bank in target.boards().items():
        hermes("kanban", "boards", "create", board)
        if bank:
            hermes("kanban-oikos", "set-board", board, bank)


def work_a_board(target, mode, board, bank):
    server = target.server
    tails = {agent: LogTail(agent) for agent in AGENTS}
    first_call = len(server.calls)
    ids = {}
    for agent in AGENTS:
        workspace = ["--workspace", f"dir:{REPO}"] if agent == "default" else []
        ids[agent] = create_card(board, f"{board} card for {agent}", "--body", f"body for {agent}", "--assignee", agent,
                                 *workspace)
    wait_until_done(board, ids.values())
    wait_until_workers_exit()
    layout = set(AGENTS) if mode == "standalone" else {"default"}
    check(gateways() == layout, f"{board}: the gateways are those of {sorted(layout)}", gateways())
    for agent, task_id in ids.items():
        wanted = bank or target.own(agent)
        log = tails[agent].read()
        used = BANK_LINE.findall(log)
        if agent == OTHER_PROVIDER:
            check(not used, f"{board}/{agent}: no Hindsight session", used)
        else:
            check(used and set(used) == {wanted}, f"{board}/{agent}: Hindsight session used {wanted}", used or "no line")
        chosen = CHOICE_LINE.findall(log)
        check(chosen == ([(board, bank)] if bank else []), f"{board}/{agent}: the plugin logged its choice", chosen)
        found = records(server, task_id)
        check([c["bank"] for c in found] == ([bank] if bank else []),
              f"{board}/{agent}: {'one record in ' + bank if bank else 'no record'}", found)
        for call in found:
            item = call["body"]["items"][0]
            check(f"stub summary for {task_id}" in item["content"] and f"body for {agent}" in item["content"]
                  and set(item["tags"]) == {f"agent:{agent}", f"board:{board}", "kanban"},
                  f"{board}/{agent}: record holds the summary, card text and tags", item)
    banks = {c["bank"] for c in server.calls[first_call:]}
    allowed = {bank} if bank else {target.own(a) for a in AGENTS}
    check(banks <= allowed, f"{board}: every memory call went to {sorted(allowed)}", banks)


def chat_uses_its_own_bank(target, agent):
    tail, first_call = LogTail(agent), len(target.server.calls)
    hermes("-p", agent, "chat", "-q", "hello")
    wait_until_workers_exit()
    used = BANK_LINE.findall(tail.read())
    own = target.own(agent)
    check(used and set(used) == {own}, f"chat/{agent}: uses its own bank after the workers", used or "no line")
    banks = {c["bank"] for c in target.server.calls[first_call:]}
    check(banks <= {own}, f"chat/{agent}: every memory call went to its own bank", banks)


def outage(target):
    server, bank = target.server, target.boards()["alpha"]
    configure_hindsight(target, "default", "http://127.0.0.1:1")  # nothing listens there: Hindsight is down
    task_id = create_card("alpha", "card during an outage", "--assignee", "default")
    wait_until_done("alpha", [task_id])
    wait_until_workers_exit()
    check(not records(server, task_id), "outage: the card is completed, and its record did not arrive")
    configure_hindsight(target, "default")
    synced = hermes("kanban-oikos", "sync")
    check("saved 1, failed 0" in synced, "outage: sync saves the one missed card", synced)
    found = records(server, task_id)
    check([c["bank"] for c in found] == [bank] and f"stub summary for {task_id}" in found[0]["body"]["items"][0]["content"],
          f"outage: one record with the summary in {bank} after sync", found)


def commands(target):
    server = target.server
    create_card("alpha", "card for a person", "--assignee", "some-person")
    before = len(server.saves())
    check("saved 0, failed 0" in hermes("kanban-oikos", "sync"), "sync finds nothing left to save")
    check(len(server.saves()) == before, "sync sent nothing")
    checked = hermes("kanban-oikos", "check")  # any exit code but 0 ends the test
    check("MISSING" not in checked, "check finds nothing missing", checked)
    noted = [line for line in checked.splitlines() if line.split()[0] == "note"]
    check(any("some-person" in line for line in noted) and any(OTHER_PROVIDER in line for line in noted),
          "check notes the person and the other memory provider", checked)


def scenario(target, mode):
    set_up(target, mode)
    for board, bank in target.boards().items():
        work_a_board(target, mode, board, bank)
    left = run("git", "-C", str(REPO), "status", "--porcelain", "--ignored")
    check(not left and not (REPO / ".hindsight").exists(), "the git workspace holds no file from the plugin", left)
    for agent in AGENTS.keys() - {OTHER_PROVIDER}:
        chat_uses_its_own_bank(target, agent)
    outage(target)
    commands(target)
    logs = "".join(p.read_text(errors="replace") for p in ROOT.rglob("*.log") if p.is_file())
    check(target.key not in logs, "no log holds the Hindsight key")


def finish(mode):
    """End the process at once: the gateways and the server thread are still running."""
    print(f"\nmode {mode}: {'FAILED ' + str(len(failures)) if failures else 'ALL PASSED'}", flush=True)
    os._exit(1 if failures else 0)


if __name__ == "__main__":
    scenario(Target(StubServer(9911, "/tmp/memory-calls.jsonl", banks=[b for b in BOARDS.values() if b])), sys.argv[1])
    finish(sys.argv[1])
