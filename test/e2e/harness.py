"""What the end-to-end scenarios share: the boards and agents, the hermes command, waiting, logs and checks."""

import json
import os
import re
import subprocess
import sys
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
    env = home(agent) / ".env"
    kept = [line for line in (env.read_text().splitlines() if env.exists() else []) if not line.startswith("HINDSIGHT_")]
    env.write_text("\n".join([*kept, f"HINDSIGHT_API_KEY={target.key}", ""]))
    config.write_text(json.dumps({"mode": "local_external", "api_url": url or target.server.url,
                                  "bank_id": target.own(agent), **AGENTS[agent]}))


def create_card(board, title, *args):
    card = json.loads(hermes("kanban", "--board", board, "create", title, *args, "--json"))
    return card.get("id") or card["task_id"]


def records(server, task_id):
    return [c for c in server.saves() if c["body"]["items"][0].get("document_id", "").endswith(f":{task_id}")]


def finish(mode):
    """End the process at once: the gateways and the server thread are still running."""
    if failures:  # the container and its logs are about to go
        for agent in AGENTS:
            log = home(agent) / "logs" / "agent.log"
            lines = log.read_text(encoding="utf-8", errors="replace").splitlines() if log.exists() else []
            print(f"\n--- warnings in the log of {agent}", *[x[:400] for x in lines if " WARNING " in x or " ERROR " in x][-40:], sep="\n")
    print(f"\nmode {mode}: {'FAILED ' + str(len(failures)) if failures else 'ALL PASSED'}", flush=True)
    os._exit(1 if failures else 0)
