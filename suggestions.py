"""Rules and skills that agents suggest for the board they work on.

Each waits as boards/<board>/suggestions/<id>.json, next to the board's guidance, and counts for nothing until the operator
approves it.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

from .banks import write_json, write_text
from .guidance import MAX_RULES, Guidance, GuidanceError, boards_dir, in_worker, parse_skill, read_text

logger = logging.getLogger(__name__)

TOOL = "kanban_suggest_guidance"
MAX_WAITING = 20


@dataclass(frozen=True)
class Suggestion:
    path: Path
    board: str
    kind: str  # rule | skill
    text: str
    name: str
    reason: str
    task_id: str

    @property
    def id(self) -> str:
        return self.path.stem


def register(ctx) -> None:
    ctx.register_tool(name=TOOL, toolset="kanban_oikos", schema=SCHEMA, handler=_suggest, check_fn=in_worker)


SCHEMA = {
    "name": TOOL,
    "description": (
        "Suggest a new rule or skill for the kanban board you are working on, when you learned something that every later "
        "agent on this board should know. The operator decides; until then nothing changes. Do not use it for notes about "
        "this one card."),
    "parameters": {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["rule", "skill"]},
            "text": {"type": "string", "description": "The rule, in one or two sentences; or the whole SKILL.md of the skill, "
                                                      "with front matter that holds name and description."},
            "name": {"type": "string", "description": "For a skill: its name, of letters, digits, - and _."},
            "reason": {"type": "string", "description": "What happened that makes this useful."},
        },
        "required": ["kind", "text"],
    },
}


def _suggest(params, **kwargs) -> str:
    try:
        return json.dumps({"id": _file_suggestion(params), "status": "waiting for the operator"})
    except GuidanceError as exc:
        return json.dumps({"error": str(exc)})
    except OSError as exc:
        return json.dumps({"error": f"the suggestion was not saved ({type(exc).__name__})"})


def _file_suggestion(params: dict) -> str:
    from hermes_cli.kanban_db import redact_review_value

    if not in_worker():
        raise GuidanceError("only an agent that works a kanban card can suggest rules or skills")
    kind = params.get("kind")
    text, name, reason = (redact_review_value(str(params.get(k) or "")).strip() for k in ("text", "name", "reason"))
    if not isinstance(params.get("text"), str) or not text:
        raise GuidanceError("text is empty")
    if kind == "rule":
        if len(text) > MAX_RULES:
            raise GuidanceError(f"a rule may have at most {MAX_RULES} characters")
    elif kind == "skill":
        parse_skill(name, Path("SKILL.md"), text)
    else:
        raise GuidanceError("kind must be rule or skill")
    guidance = Guidance(os.environ.get("HERMES_KANBAN_BOARD", ""))
    if sum(s.board == guidance.board for s in suggestions()) >= MAX_WAITING:
        raise GuidanceError(f"{MAX_WAITING} suggestions for this board are already waiting for the operator")
    id = uuid.uuid4().hex[:8]
    write_json(guidance.folder / "suggestions" / f"{id}.json", {
        "kind": kind, "text": text, "name": name, "reason": reason[:1_000], "task_id": os.environ["HERMES_KANBAN_TASK"],
        "created_at": int(time.time()),
    })
    return id


def suggestions() -> Iterator[Suggestion]:
    """What waits for the operator. A file that is no suggestion is skipped."""
    for path in sorted(boards_dir().glob("*/suggestions/*.json")):
        try:
            data = json.loads(read_text(path))
            yield Suggestion(path, unquote(path.parent.parent.name),
                             *(str(data[k]) for k in ("kind", "text", "name", "reason", "task_id")))
        except (GuidanceError, ValueError, KeyError, TypeError):
            logger.warning("kanban-oikos: %s is not a suggestion", path)


def find_suggestion(id: str) -> Suggestion:
    for suggestion in suggestions():
        if suggestion.id == id:
            return suggestion
    raise GuidanceError(f"no suggestion {id!r} is waiting")


def approve(suggestion: Suggestion, replace: bool = False) -> str:
    """Put the suggestion into effect; what was done."""
    guidance = Guidance(suggestion.board)
    if suggestion.kind == "rule":
        guidance.set_rules(f"{guidance.rules()}\n\n{suggestion.text}")
        done = f"added the rule to board {suggestion.board!r}"
    else:
        if (guidance.folder / "skills" / suggestion.name).exists() and not replace:
            raise GuidanceError(f"board {suggestion.board!r} already has a skill {suggestion.name!r}; use --replace")
        with tempfile.TemporaryDirectory() as source:
            write_text(Path(source) / "SKILL.md", suggestion.text + "\n")
            guidance.add_skill(suggestion.name, Path(source))
        done = f"added the skill {suggestion.name!r} to board {suggestion.board!r}"
    suggestion.path.unlink()
    return done
