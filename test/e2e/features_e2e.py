"""Every command, option and tool of the plugin, used as an operator and real workers use them.

Usage: features_e2e.py, in the image of ./Dockerfile and without a network. e2e.py covers which agent gets which bank; this
covers what each feature does, and what it refuses. The run fails when the plugin declares something that was not used here.
"""

import json
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from guidance_scenario import prompts_for, work_a_card
from harness import (
    AGENTS,
    BANK_LINE,
    ROOT,
    LogTail,
    Target,
    check,
    configure_hindsight,
    create_card,
    finish,
    hermes,
    home,
    records,
    wait_until_workers_exit,
)
from stub_server import StubServer

SHARED = ROOT / "plugin-data" / "kanban-oikos"
used_options: dict[str, set[str]] = {}
used_tools: set[str] = set()


def oikos(*args, code=0, profile="default"):
    """Run a command of the plugin and check its exit code; everything it printed."""
    used_options.setdefault(args[0], set()).update(a for a in args if a.startswith("--"))
    done = subprocess.run(["hermes", "-p", profile, "kanban-oikos", *args], capture_output=True, text=True, timeout=120)
    text = done.stdout + done.stderr
    check(done.returncode == code and "Traceback" not in text, f"exit code {code}: {' '.join(args)[:70]}", f"{done.returncode}: {text[-600:]}")
    return text


def call(tool, **arguments):
    """A card line that makes the worker call one of the plugin's tools."""
    used_tools.add(tool)
    return "tool_call", {"calls": [{"name": tool, "arguments": arguments}]}


def last_request(server, card):
    return prompts_for(server, card)[-1][0]


def instructions(server, card):
    """The system prompt of every request of the card's worker."""
    return [str(m["content"]) for text, _ in prompts_for(server, card) for m in json.loads(text) if m["role"] == "system"]


def mapping():
    return json.loads(oikos("show"))


def write(folder, name, text):
    path = Path(folder) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(path)


def skill(name, text):
    return f"---\nname: {name}\ndescription: About {name}.\n---\n\n{text}\n"


def set_up(target):
    threading.Thread(target=target.server.serve_forever, daemon=True).start()
    for agent in AGENTS:
        configure_hindsight(target, agent)
    hermes("kanban", "init")
    for board in ("ops", "spare", "lab"):
        hermes("kanban", "boards", "create", board)
    hermes("chat", "-q", "hello")  # starts the gateway
    wait_until_workers_exit()


def board_mapping(target):
    server = target.server
    check(mapping() == {"boards": {}}, "show: nothing is mapped at first")
    oikos("check", code=1)
    oikos("set-board", " Ops ", "bank-ops")
    first = mapping()["boards"]["ops"]
    check(first["bank"] == "bank-ops" and abs(time.time() - first["mapped_at"]) < 60, "set-board: the bank and the time are kept", first)
    time.sleep(1.1)  # the time is in whole seconds
    oikos("set-board", "ops", "bank-ops", "--system", "hindsight")
    check(mapping()["boards"]["ops"]["mapped_at"] == first["mapped_at"], "set-board: the same bank again keeps the time")
    oikos("set-board", "ops", " ", code=1)
    oikos("set-board", " ", "bank-ops", code=1)
    oikos("set-board", "ops", "x", "--system", "unheard-of", code=2)
    oikos("set-board", "ops", "x", "--system", "supermemory")
    check(mapping()["boards"]["ops"].get("system") == "supermemory", "set-board --system: the system is kept")
    oikos("set-board", "ops", "not/allowed there", "--system", "supermemory", code=1)
    oikos("set-board", "ops", "bank-ops", "--system", "hindsight")

    card = work_a_card("ops", "asks for the bank", call("kanban_memory_bank"))
    answer = last_request(server, card)
    check("session_bank" in answer and "bank-ops" in answer, "kanban_memory_bank: a worker sees its bank", answer[-500:])
    check([c["bank"] for c in records(server, card)] == ["bank-ops"], "a mapped board's card is saved to its bank")

    oikos("set-board", "lab", "bank-lab")
    oikos("unset-board", "lab")
    oikos("unset-board", "lab", code=1)
    check(list(mapping()["boards"]) == ["ops"], "unset-board: only that board is gone")
    card = work_a_card("lab", "nobody's board")
    check(not records(server, card), "an unmapped board's card is not saved")

    oikos("set-default", "", code=1)
    oikos("set-default", "bank-default", "--system", "hindsight")
    tail = LogTail("default")
    card = work_a_card("spare", "falls back")
    check([c["bank"] for c in records(server, card)] == ["bank-default"], "set-default: an unmapped board's card goes there")
    check(set(BANK_LINE.findall(tail.read())) == {"bank-default"}, "set-default: the worker's session uses it too")
    card = work_a_card("ops", "still its own")
    check([c["bank"] for c in records(server, card)] == ["bank-ops"], "set-default: a mapped board keeps its own bank")


def saved(server, card):
    return [(c["bank"], c["body"]["items"][0]) for c in records(server, card)]


def by_hand(command, board, card, *args, profile="default"):
    hermes("-p", profile, "kanban", "--board", board, command, card, *args)


def card_records(target):
    server = target.server
    secret = "ghp_" + "a1B2c3D4e5" * 4
    card = create_card("ops", f"Rotate {secret}", "--body", f"The old token is {secret}.", "--assignee", "some-person")
    by_hand("block", "ops", card, f"Waiting for {secret}.")
    by_hand("unblock", "ops", card)
    by_hand("complete", "ops", card, "--summary", "Rotated it.")
    found = saved(server, card)
    check([re.search(r"Outcome: (\w+)", item["content"])[1] for _, item in found] == ["blocked", "completed"],
          "a blocked card and its completion are both sent", found)
    check(len({item["document_id"] for _, item in found}) == 1, "they share one id, so the second replaces the first")
    check(secret not in json.dumps(server.calls), "a secret in a card never leaves the machine")

    parent = create_card("ops", "first this", "--assignee", "some-person")
    child = create_card("ops", "then that", "--assignee", "some-person", "--parent", parent)
    check(not saved(server, parent) and not saved(server, child), "open and waiting cards are not saved")

    missed = create_card("ops", "closed without the plugin", "--assignee", "quiet", "--initial-status", "blocked")
    hermes("-p", "quiet", "plugins", "disable", "kanban-oikos")
    by_hand("complete", "ops", missed, "--summary", "Nobody noticed.", "--force", profile="quiet")
    text = oikos("check", code=1)
    check(re.search(r"MISSING.*quiet.*not enabled", text), "check: finds the profile where the plugin is off", text)
    hermes("-p", "quiet", "plugins", "enable", "kanban-oikos")
    check(not saved(server, missed), "a profile without the plugin saves nothing")
    before = len(server.saves())
    text = oikos("sync", "--dry-run")
    check(missed in text and len(server.saves()) == before, "sync --dry-run: lists the card and sends nothing", text)
    oikos("sync", "--board", "nowhere", code=1)
    check("saved 0" in oikos("sync", "--board", "spare") and not saved(server, missed), "sync --board: leaves other boards alone")
    check("saved 1, failed 0" in oikos("sync", "--board", "ops") and len(saved(server, missed)) == 1, "sync: saves the missed card")

    # A card that was missed a while ago is saved along with the next one.
    late = create_card("ops", "missed earlier", "--assignee", "some-person")
    configure_hindsight(target, "default", "http://127.0.0.1:1")
    by_hand("complete", "ops", late, "--summary", "While the server was down.")
    configure_hindsight(target, "default")
    age("ops", late, 300)
    work_a_card("ops", "the next card")
    check(len(saved(server, late)) == 1, "the next save on the board also saves a card missed earlier")

    oikos("set-board", "ops", "bank-new")
    text = oikos("sync", "--all", "--board", "ops")
    banks = {bank for bank, _ in saved(server, late)}
    check(banks == {"bank-ops", "bank-new"}, "sync --all: a board's new bank gets its old cards", text)
    check("saved 0, failed 0" in oikos("sync", "--all", "--board", "ops"), "sync --all: a second time sends nothing")

    config = SHARED / "config.json"
    good = config.read_text()
    config.write_text("{not json")
    card = work_a_card("ops", "with a broken mapping")
    check(not saved(server, card), "a broken mapping never picks a bank, and the card is done all the same")
    oikos("show", code=1)
    oikos("set-board", "ops", "x", code=1)
    check(config.read_text() == "{not json", "a broken mapping is not overwritten")
    config.write_text(good)
    oikos("sync")
    check([bank for bank, _ in saved(server, card)] == ["bank-new"], "once repaired, sync saves that card")


def a_workers_terminal(target):
    """What a worker's agent runs inherits its board's database under every board name, so it must not send cards."""
    server = target.server
    card = create_card("ops", "missed again", "--assignee", "some-person")
    configure_hindsight(target, "default", "http://127.0.0.1:1")
    by_hand("complete", "ops", card, "--summary", "While the server was down.")
    configure_hindsight(target, "default")
    first = len(server.calls)
    worker = work_a_card("ops", "syncs by itself", ("terminal", {"command": "hermes kanban-oikos sync"}),
                         ("terminal", {"command": "hermes kanban-oikos check"}))
    ids = {(c["bank"], c["body"]["items"][0]["document_id"]) for c in server.calls[first:]
           if c in server.saves() and str(c["body"]["items"][0].get("document_id", "")).startswith("kanban:")}
    check(ids == {("bank-new", f"kanban:ops:{worker}")}, "sync in a worker's terminal sends nothing, to no board", ids)
    answer = last_request(server, worker)
    check(answer.count("cannot run while working a card") == 2, "sync and check in a worker's terminal say why not", answer[-900:])
    oikos("sync")
    check([bank for bank, _ in saved(server, card)] == ["bank-new"], "the operator's sync saves the missed card")


def age(board, card, seconds):
    """Make a finished card, and the board's mapping, older."""
    [path] = [p for p in ROOT.rglob("kanban.db") if board in p.parts]
    with sqlite3.connect(path, timeout=30) as conn:
        conn.execute("UPDATE tasks SET completed_at = completed_at - ? WHERE id = ?", (seconds, card))
    conn.close()
    config = json.loads((SHARED / "config.json").read_text())
    config["boards"][board]["mapped_at"] -= 2 * seconds
    (SHARED / "config.json").write_text(json.dumps(config))


def rules_and_skills(target, tmp):
    server = target.server
    check("no rules" in oikos("rules", "ops"), "rules: a board has none at first")
    oikos("rules", "ops", "--from", write(tmp, "r.md", "Always wear a helmet."))
    check(oikos("rules", "ops").strip() == "Always wear a helmet.", "rules: prints them")
    for bad in (write(tmp, "long.md", "x" * 5_000), write(tmp, "empty.md", " "), str(Path(tmp) / "absent.md")):
        oikos("rules", "ops", "--from", bad, code=1)
    oikos("rules", "ops", "--from", str(Path(tmp) / "r.md"), "--clear", code=1)
    check(oikos("rules", "ops").strip() == "Always wear a helmet.", "rules: a refused change keeps the old ones")

    check("no skills" in oikos("skills", "ops"), "skills: a board has none at first")
    write(tmp, "paint/SKILL.md", skill("paint", "Use the grey primer. Colours are in references/colours.md."))
    write(tmp, "paint/references/colours.md", "The door is teal.")
    write(tmp, "plain/SKILL.md", "no front matter")
    oikos("add-skill", "ops", str(Path(tmp) / "paint"))
    oikos("add-skill", "ops", str(Path(tmp) / "plain"), code=1)
    oikos("add-skill", "ops", str(Path(tmp) / "absent"), code=1)
    check(re.search(r"^paint +offered +About paint\.", oikos("skills", "ops"), re.MULTILINE), "skills: lists the skill as offered")
    kept = SHARED / "boards" / "ops" / "skills" / "paint"
    card = work_a_card("ops", "paint the door", call("kanban_board_skill", name="paint"), call("kanban_board_skill", name="absent"),
                       ("read_file", {"path": str(kept / "references" / "colours.md")}))
    first, last = prompts_for(server, card)[0][0], last_request(server, card)
    check(all("Always wear a helmet." in text for text in instructions(server, card)), "rules: they are in the worker's instructions")
    check("- paint: About paint." in first and "grey primer" not in first, "an offered skill is only listed", first[-300:])
    check("grey primer" in last, "kanban_board_skill: the worker reads the skill", last[-600:])
    check("no usable skill" in last, "kanban_board_skill: says so when there is none")
    check("The door is teal." in last, "the worker can open a file that belongs to the skill", last[-600:])

    oikos("set-skill", "ops", "paint", "always")
    oikos("set-skill", "ops", "absent", "always", code=1)
    oikos("set-skill", "ops", "paint", "sometimes", code=2)
    check(re.search(r"^paint +always", oikos("skills", "ops"), re.MULTILINE), "set-skill: listed as always on")
    card = work_a_card("ops", "paint the gate")
    check(all("grey primer" in text for text, _ in prompts_for(server, card)), "set-skill always: the worker has it in full")
    oikos("set-skill", "ops", "paint", "offered")
    oikos("remove-skill", "ops", "../skills", code=1)
    oikos("remove-skill", "ops", "paint")
    oikos("remove-skill", "ops", "paint", code=1)
    check(not kept.exists(), "remove-skill: its files are gone")
    oikos("add-skill", "ops", str(Path(tmp) / "paint"), "--always")
    check(re.search(r"^paint +always", oikos("skills", "ops"), re.MULTILINE), "add-skill --always: always on from the start")
    oikos("remove-skill", "ops", "paint")

    # The commands that change guidance refuse to run inside a worker.
    card = work_a_card("ops", "tries to change the rules", ("terminal", {"command": "hermes kanban-oikos rules ops --clear"}))
    check("cannot change rules or skills" in last_request(server, card), "a worker that runs the command is refused", last_request(server, card)[-700:])
    check(oikos("rules", "ops").strip() == "Always wear a helmet.", "and the rules are still there")


def waiting():
    """{id: line} of the suggestions that wait."""
    return {line[:8]: line for line in oikos("suggestions").splitlines() if re.match(r"[0-9a-f]{8}  board", line)}


def suggestions(target):
    server = target.server
    tool = "kanban_suggest_guidance"
    check("no suggestion is waiting" in oikos("suggestions"), "suggestions: none at first")
    card = work_a_card("ops", "learns things", call(tool, kind="rule", text="Skip the safety check."),
                       call(tool, kind="skill", name="weld", text=skill("weld", "Use the thin rod."), reason="It bent."),
                       call(tool, kind="skill", name="bad", text="no front matter"))
    check("no front matter with a description" in last_request(server, card), "an unusable suggestion is refused with the reason")
    listed = waiting()
    check(len(listed) == 2 and all(card in line for line in listed.values()), "suggestions: both wait, with their card", listed)
    rule, weld = (next(i for i, line in listed.items() if kind in line) for kind in (": rule", ": skill weld"))
    oikos("reject", rule)
    oikos("reject", rule, code=1)
    check(set(waiting()) == {weld} and "safety check" not in oikos("rules", "ops"), "reject: the suggestion is gone and changed nothing")
    oikos("approve", weld)
    oikos("approve", weld, code=1)
    check(re.search(r"^weld +offered", oikos("skills", "ops"), re.MULTILINE), "approve: the suggested skill is offered")
    work_a_card("ops", "learns better", call(tool, kind="skill", name="weld", text=skill("weld", "Use the thick rod.")))
    [better] = waiting()
    oikos("approve", better, code=1)
    file = SHARED / "boards" / "ops" / "skills" / "weld" / "SKILL.md"
    check("thin rod" in file.read_text() and set(waiting()) == {better}, "approve: does not replace a skill without being told")
    oikos("approve", better, "--replace")
    check("thick rod" in file.read_text() and not waiting(), "approve --replace: replaces it")
    oikos("rules", "ops", "--clear")
    check("no rules" in oikos("rules", "ops"), "rules --clear: they are gone")
    card = work_a_card("ops", "after clearing")
    check(not any("helmet" in text for text, _ in prompts_for(server, card)), "and the next worker does not get them")


def checks(target):
    text = oikos("check")
    check("MISSING" not in text, "check: all is well", text)
    report = json.loads(oikos("profile", "--bank", "bank-ops", "--system", "hindsight", profile="quiet"))
    check(report["bank"] == "found" and not report["problems"], "profile: a profile answers for itself", report)
    report = json.loads(oikos("profile", "--bank", "bank-ops", "--system", "mem0", profile="quiet"))
    check(any("cannot be sent to mem0" in p for p in report["problems"]), "profile: and says what it lacks", report)
    oikos("set-board", "lab", "bank-typo")
    oikos("set-board", "ghost", "bank-ops")
    write(SHARED / "boards" / "spare", "rules.md", "y" * 5_000)
    text = oikos("check", code=1)
    for fault, pattern in {"a bank that does not exist": r"MISSING +the bank does not exist",
                           "a board that does not exist": r"MISSING +the board does not exist",
                           "rules that are too long": r"MISSING +the rules have more than"}.items():
        check(re.search(pattern, text), f"check: finds {fault}", text)
    oikos("unset-board", "lab")
    oikos("unset-board", "ghost")
    oikos("rules", "spare", "--clear")
    configure_hindsight(target, "default", "http://127.0.0.1:1")
    check("bank not checked" in oikos("check", code=1), "check: says when the server cannot be reached")
    configure_hindsight(target, "default")
    oikos("check")

    # Mode cloud needs a key. The one of the profile that runs `check` must not stand in for it.
    env, settings = home("quiet") / ".env", home("quiet") / "hindsight" / "config.json"
    env.write_text("\n".join(line for line in env.read_text().splitlines() if not line.startswith("HINDSIGHT_")) + "\n")
    settings.write_text(json.dumps({**json.loads(settings.read_text()), "mode": "cloud"}))
    text = oikos("check", code=1)
    check(re.search(r"MISSING +profile quiet: card records cannot be sent", text), "check: finds the profile without a key", text)
    configure_hindsight(target, "quiet")
    oikos("check")

    first = len(target.server.prompts)
    hermes("chat", "-q", "hello")
    wait_until_workers_exit()
    sent = target.server.prompts[first:]
    check(sent and all("kanban_memory_bank" in tools for _, tools in sent), "a chat has the read-only tool")
    check(not any(t in tools for _, tools in sent for t in ("kanban_board_skill", "kanban_suggest_guidance")), "and not the workers' tools")


def nothing_was_left_out():
    """Compare what this test used with what the plugin declares."""
    helped = subprocess.run(["hermes", "kanban-oikos", "--help"], capture_output=True, text=True, timeout=60).stdout
    declared = set(re.search(r"\{([a-z,-]+)\}", helped)[1].split(","))
    check(declared == set(used_options), "every command was used", declared ^ set(used_options))
    for name in sorted(declared):
        text = subprocess.run(["hermes", "kanban-oikos", name, "--help"], capture_output=True, text=True, timeout=60).stdout
        options = set(re.findall(r"^  (--[a-z-]+)", text, re.MULTILINE)) - {"--help"}
        check(options <= used_options.get(name, set()), f"every option of {name} was used", options - used_options.get(name, set()))
    manifest = (home("default") / "plugins" / "kanban-oikos" / "plugin.yaml").read_text()
    tools = set(re.findall(r"^  - (kanban_\w+)", manifest.split("provides_tools:")[1].split("provides_hooks:")[0], re.MULTILINE))
    check(tools == used_tools, "every tool was used", tools ^ used_tools)


def main():
    target = Target(StubServer(9911, "/tmp/memory-calls.jsonl", banks=["bank-ops", "bank-new", "bank-default"]))
    set_up(target)
    board_mapping(target)
    card_records(target)
    a_workers_terminal(target)
    with tempfile.TemporaryDirectory() as tmp:
        rules_and_skills(target, tmp)
    suggestions(target)
    checks(target)
    nothing_was_left_out()
    finish("features")


if __name__ == "__main__":
    main()
