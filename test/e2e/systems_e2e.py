"""End-to-end test of the memory systems: real workers whose agents use the systems' own Hermes plugins.

Usage: systems_e2e.py true|false|standalone (see e2e.py), in the "systems" stage of ./Dockerfile and without a network.
Every system has a profile of its name and two boards that keep their cards in it. stubs/ holds its test double.
"""

import importlib
import sys
import threading

import harness
from harness import (
    CHOICE_LINE,
    ROOT,
    LogTail,
    check,
    create_card,
    finish,
    hermes,
    home,
    wait_until_done,
    wait_until_workers_exit,
)
from stub_server import StubServer

SYSTEMS = ("mem0", "honcho", "openviking", "supermemory")
# What `check` says without the step of INSTALL.md that connects the system.
TO_CONNECT = {"mem0": "mem0.json has a user_id", "honcho": "honcho.json has no block",
              "openviking": "OPENVIKING_ACCOUNT is set for this profile", "supermemory": "memory_scope user splits"}
SHARED = ROOT / "plugin-data" / "kanban-oikos"


def space_of(system, board):
    return f"space-{system}-{board}"


def configure(system, module, url):
    """The profile's settings, with the step that connects it to its boards."""
    module.configure(home(system), url, f"own-{system}", tuple(space_of(system, board) for board in ("a", "b")))


def asked_to_connect(stubs):
    """Before the step that connects each system, `check` names it."""
    cards = {}
    for system in TO_CONNECT:
        module, stub = stubs[system]
        module.configure(home(system), stub.url, f"own-{system}")
        cards[system] = create_card(f"{system}-a", "not yet", "--assignee", system, "--initial-status", "blocked")
    text = hermes("kanban-oikos", "check", ok=(1,))
    for system, reason in TO_CONNECT.items():
        check(f"MISSING  profile {system}: {reason}" in text, f"{system}: check asks for the missing step", text)
        hermes("kanban", "--board", f"{system}-a", "archive", cards[system])
        module, stub = stubs[system]
        configure(system, module, stub.url)


def set_up(mode, stubs):
    harness.AGENTS = {name: {} for name in ("default", *SYSTEMS)}  # what harness.gateways and harness.finish go through
    if mode == "standalone":
        for system in SYSTEMS:
            hermes("-p", system, "config", "set", "gateway.standalone", "true")
    else:
        hermes("config", "set", "gateway.multiplex_profiles", mode)
    hermes("kanban", "init")
    hermes("kanban", "boards", "create", "free")
    for system, (module, stub) in stubs.items():
        configure(system, module, stub.url)
        for board in ("a", "b"):
            hermes("kanban", "boards", "create", f"{system}-{board}")
            hermes("kanban-oikos", "set-board", f"{system}-{board}", space_of(system, board), "--system", system)
    asked_to_connect(stubs)
    hermes("chat", "-q", "hello")
    wait_until_workers_exit()


def moved(stub, mark):
    """(spaces read, spaces written) by agents since *mark*."""
    new = stub.traffic()[mark:]
    return {s for kind, s in new if kind == "read"}, {s for kind, s in new if kind == "write"}


def work(stubs, board_of):
    """One card for every system's agent, each on the board that *board_of* names; {system: (card, log, traffic)}."""
    marks = {system: (LogTail(system), len(stub.traffic())) for system, (_, stub) in stubs.items()}
    cards = {system: create_card(board_of(system), f"card for {system}", "--body", "\n".join([f"body for {system}", *module.CARD_CALLS]),
                                 "--assignee", system) for system, (module, _) in stubs.items()}
    for board in {board_of(system) for system in stubs}:
        wait_until_done(board, [card for system, card in cards.items() if board_of(system) == board])
    wait_until_workers_exit()
    return {system: (cards[system], tail.read(), moved(stubs[system][1], mark)) for system, (tail, mark) in marks.items()}


def on_its_boards(stubs):
    for board in ("a", "b"):
        for system, (card, log, traffic) in work(stubs, lambda system, board=board: f"{system}-{board}").items():
            space, where = space_of(system, board), f"{system}-{board}"
            check(traffic == ({space}, {space}), f"{where}: the agent read and wrote only {space}", traffic)
            check(CHOICE_LINE.findall(log) == [(where, space)], f"{where}: the plugin logged its choice", log[-300:])
            found = stubs[system][1].records(space)
            check(list(found) == [f"kanban:{where}:{card}"], f"{where}: one record in {space}", list(found))
            text = "".join(found.values())
            check(f"stub summary for {card}" in text and f"body for {system}" in text, f"{where}: the record holds the card", text)


def elsewhere(stubs):
    for system, (_, log, traffic) in work(stubs, lambda system: "free").items():
        own = f"own-{system}"
        check(traffic == ({own}, {own}), f"free/{system}: the agent read and wrote only {own}", traffic)
        check(not CHOICE_LINE.findall(log), f"free/{system}: the plugin chose nothing")
    for system, (_, stub) in stubs.items():
        mark = len(stub.traffic())
        hermes("-p", system, "chat", "-q", "hello")
        wait_until_workers_exit()
        read, written = moved(stub, mark)
        check(read | written <= {f"own-{system}"}, f"chat/{system}: only its own space", (read, written))


def replaced_and_caught_up(stubs):
    """The cards belong to a person, so that no worker takes them between two commands."""
    for system, (module, stub) in stubs.items():
        board, space = f"{system}-a", space_of(system, "a")
        before = stub.records(space)
        card = create_card(board, "Repair the pump", "--assignee", "some-person")
        key = f"kanban:{board}:{card}"
        hermes("-p", system, "kanban", "--board", board, "block", card, "It waits for a gasket.")
        check("It waits for a gasket." in stub.records(space).get(key, ""), f"{system}: a blocked card is recorded")
        hermes("-p", system, "kanban", "--board", board, "unblock", card)
        hermes("-p", system, "kanban", "--board", board, "complete", card, "--summary", "Seal K-42 was fitted.")
        now = stub.records(space)
        check("Seal K-42" in now.get(key, "") and "gasket" not in now.get(key, ""), f"{system}: completing it replaced that record", now.get(key))
        check(set(now) == {*before, key} and all(now[k] == text for k, text in before.items()), f"{system}: other records stayed as they were")
        configure(system, module, "http://127.0.0.1:1")
        late = create_card(board, "card during an outage", "--assignee", "some-person")
        hermes("-p", system, "kanban", "--board", board, "complete", late, "--summary", "Done in the dark.")
        configure(system, module, stub.url)
        check(f"kanban:{board}:{late}" not in stub.records(space), f"{system}: no record while the server is down")
        synced = hermes("-p", system, "kanban-oikos", "sync", "--board", board)
        check("saved 1, failed 0" in synced and "Done in the dark." in stub.records(space).get(f"kanban:{board}:{late}", ""),
              f"{system}: sync saves the missed card", synced)


def main():
    mode = sys.argv[1]
    model = StubServer(9911, "/tmp/memory-calls.jsonl")
    threading.Thread(target=model.serve_forever, daemon=True).start()
    modules = {system: importlib.import_module(f"stubs.{system}") for system in SYSTEMS}
    stubs = {system: (module, module.Stub(9921 + i, SHARED)) for i, (system, module) in enumerate(modules.items())}
    set_up(mode, stubs)
    on_its_boards(stubs)
    elsewhere(stubs)
    replaced_and_caught_up(stubs)
    checked = hermes("kanban-oikos", "check")  # any exit code but 0 ends the test
    check("MISSING" not in checked, "check finds nothing missing", checked)
    check(not [c for c in model.calls if c["bank"]], "nothing went to Hindsight", model.calls[:3])
    finish(f"{mode}, systems")


if __name__ == "__main__":
    main()
