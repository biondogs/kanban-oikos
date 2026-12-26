"""Rules, skills and suggestions with real workers, judged by what the stub model is sent."""

import json
import re
import tempfile
from pathlib import Path

from harness import check, create_card, hermes, wait_until_done, wait_until_workers_exit

RULES = {"alpha": "Never restart pump A-1.", "beta": "Ask Berta before you order parts."}
# board: {skill: (its text, always on)}
SKILLS = {
    "alpha": {"deploy": ("Deploy through the blue lane.", False), "safety": ("Wear the green gloves.", True)},
    "beta": {"greet": ("Greet with a bow.", False)},
}
TOOL = "kanban_suggest_guidance"  # Hermes lists plugin tools in the description of tool_search, and tool_call runs them
NEW_RULE = "Check valve V-9 before you start."


def set_up():
    with tempfile.TemporaryDirectory() as tmp:
        for board, text in RULES.items():
            file = Path(tmp) / "rules.md"
            file.write_text(text, encoding="utf-8")
            hermes("kanban-oikos", "rules", board, "--from", str(file))
        for board, skills in SKILLS.items():
            for name, (text, always) in skills.items():
                folder = Path(tmp) / board / name
                folder.mkdir(parents=True)
                (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: About {name}.\n---\n\n{text}\n", encoding="utf-8")
                hermes("kanban-oikos", "add-skill", board, str(folder), *(["--always"] if always else []))


def prompts_for(server, task_id):
    return [(text, tools) for text, tools in server.prompts if f"work kanban task {task_id}" in text]


def check_board(target, board, ids):
    """Every worker of the board got the board's own guidance, and nothing of another board's."""
    for agent, task_id in ids.items():
        sent = prompts_for(target.server, task_id)
        where = f"{board}/{agent}"
        check(sent, f"{where}: the model was asked", target.server.prompts[-1:])
        for other, rule in RULES.items():
            check(all((rule in text) == (other == board) for text, _ in sent),
                  f"{where}: the rules of {other} are {'in' if other == board else 'not in'} every request")
        for other, skills in SKILLS.items():
            for name, (body, always) in skills.items():
                check(all((f"- {name}: About {name}." in text) == (other == board) for text, _ in sent),
                      f"{where}: the skill {name} is {'offered' if other == board else 'not offered'}")
                check(all((body in text) == (other == board and always) for text, _ in sent),
                      f"{where}: the text of the skill {name} is {'in' if other == board and always else 'not in'} every request")
        check(all(TOOL in tools for _, tools in sent), f"{where}: it may suggest guidance", sent[0][1][-1500:] if sent else "")


def check_chats(target, first_prompt):
    """What was sent for ordinary chats since *first_prompt* holds no guidance."""
    sent = target.server.prompts[first_prompt:]
    texts = [*RULES.values(), *(body for skills in SKILLS.values() for body, _ in skills.values()), "of the kanban board"]
    check(sent and not any(t in text for text, _ in sent for t in texts), "chats: no board's rules or skills")
    check(sent and not any(TOOL in tools for _, tools in sent), "chats: guidance cannot be suggested")


def work_a_card(board, title, *calls):
    """A card whose worker makes these tool calls first; its id."""
    body = "\n".join(f"CALL {name} {json.dumps(params)}" for name, params in calls)
    task_id = create_card(board, title, "--body", body or "nothing special", "--assignee", "default")
    wait_until_done(board, [task_id])
    wait_until_workers_exit()
    return task_id


def suggestions(target):
    server = target.server
    card = work_a_card("alpha", "card that teaches something", ("tool_call", {"calls": [{"name": "kanban_board_skill", "arguments": {"name": "deploy"}}]}),
                       ("tool_call", {"calls": [{"name": TOOL, "arguments": {
                           "kind": "rule", "text": NEW_RULE, "reason": "It was stuck."}}]}))
    last = prompts_for(server, card)[-1][0]
    check(SKILLS["alpha"]["deploy"][0] in last, "the worker could read the offered skill", last[-600:])
    listed = hermes("kanban-oikos", "suggestions")
    check(NEW_RULE in listed and card in listed and "It was stuck." in listed, "the suggestion waits for the operator", listed)

    def is_a_rule():
        """Whether it is in the instructions of a later worker. A real memory may recall it from the first card as well."""
        requests = [json.loads(text) for text, _ in prompts_for(server, work_a_card("alpha", "a later card"))]
        print("mentioned by", {m["role"] for r in requests for m in r if NEW_RULE in json.dumps(m, ensure_ascii=False)} or "nobody")
        return all(NEW_RULE in str(m["content"]) for r in requests for m in r if m["role"] == "system")

    check(not is_a_rule(), "a suggestion changes nothing")
    hermes("kanban-oikos", "approve", re.search(r"^[0-9a-f]{8}", listed, re.MULTILINE).group())
    check(is_a_rule(), "the approved rule reaches the next worker")
    check("no suggestion is waiting" in hermes("kanban-oikos", "suggestions"), "no suggestion is left")
    texts = [body for skills in SKILLS.values() for body, _ in skills.values()] + list(RULES.values())
    kept = [c for c in server.saves() if any(t in json.dumps(c["body"], ensure_ascii=False) for t in texts)
            and card not in json.dumps(c["body"])]
    check(not kept, "rules and skills are not saved as memories", kept[:1])
    check(hermes("kanban-oikos", "check").count("  ok       rules (") == len(RULES), "check reports the rules and skills")
