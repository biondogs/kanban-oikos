"""End-to-end test: real dispatched workers with a stub model and a Hindsight server.

Usage: e2e.py true|false|standalone, in the image of ./Dockerfile and without a network: the server is the stub.
live.py runs the same scenario against a real server. run.sh starts both.

true and false are gateway.multiplex_profiles. Hermes 1.1.1 has retired false: the gateway rewrites it to true and
serves every profile. "standalone" (gateway.standalone in the named profiles) is what still gives each its own gateway.
"""

import sys
import threading

import guidance_scenario
from harness import (
    AGENTS,
    BANK_LINE,
    BOARDS,
    CHOICE_LINE,
    OTHER_PROVIDER,
    REPO,
    ROOT,
    LogTail,
    Target,
    check,
    configure_hindsight,
    create_card,
    finish,
    gateways,
    hermes,
    records,
    run,
    wait_until_done,
    wait_until_workers_exit,
)
from stub_server import StubServer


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
    guidance_scenario.set_up()
    # Start the gateway, as on a real machine. Cards that are dispatched together would race to start it.
    hermes("chat", "-q", "hello")
    wait_until_workers_exit()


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
        check(chosen == ([(board, bank)] if bank and agent != OTHER_PROVIDER else []), f"{board}/{agent}: the plugin logged its choice", chosen)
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
    guidance_scenario.check_board(target, board, ids)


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
    first_prompt = len(target.server.prompts)
    for agent in AGENTS.keys() - {OTHER_PROVIDER}:
        chat_uses_its_own_bank(target, agent)
    guidance_scenario.check_chats(target, first_prompt)
    guidance_scenario.suggestions(target)
    outage(target)
    commands(target)
    logs = "".join(p.read_text(errors="replace") for p in ROOT.rglob("*.log") if p.is_file())
    check(target.key not in logs, "no log holds the Hindsight key")


if __name__ == "__main__":
    scenario(Target(StubServer(9911, "/tmp/memory-calls.jsonl", banks=[b for b in BOARDS.values() if b])), sys.argv[1])
    finish(sys.argv[1])
