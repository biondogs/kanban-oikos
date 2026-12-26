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
from typing import Annotated, Literal
from urllib.parse import unquote

from hermes_sdk import Plugin, ToolCall, ToolError
from pydantic import Field

from . import host
from .banks import write_json, write_text
from .guidance import (
    MAX_RULES,
    Guidance,
    GuidanceError,
    boards_dir,
    in_worker,
    parse_skill,
    read_text,
)

logger = logging.getLogger(__name__)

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


group = Plugin()


@group.tool(available=in_worker, toolset="kanban_oikos")
def kanban_suggest_guidance(
    call: ToolCall,
    kind: Literal["rule", "skill"],
    text: Annotated[str, Field(description="The rule, in one or two sentences; or the whole SKILL.md of the skill, with front "
                                           "matter that holds name and description.")],
    name: Annotated[str, Field(description="For a skill: its name, of letters, digits, - and _.")] = "",
    reason: Annotated[str, Field(description="What happened that makes this useful.")] = "",
):
    """Suggest a new rule or skill for the kanban board you are working on, when you learned something that every later agent
    on this board should know. The operator decides; until then nothing changes. Do not use it for notes about this one card."""
    try:
        with host.serving(call.services):
            return {"id": _file_suggestion(kind, text, name, reason), "status": "waiting for the operator"}
    except GuidanceError as exc:
        return ToolError(str(exc))
    except OSError as exc:
        return ToolError(f"the suggestion was not saved ({type(exc).__name__})")


def _file_suggestion(kind: str, text: str, name: str, reason: str) -> str:
    if not in_worker():
        raise GuidanceError("only an agent that works a kanban card can suggest rules or skills")
    text, name, reason = (host.redact(value).strip() for value in (text, name, reason))
    if not text:
        raise GuidanceError("text is empty")
    if kind == "skill":
        parse_skill(name, Path("SKILL.md"), text)
    elif len(text) > MAX_RULES:
        raise GuidanceError(f"a rule may have at most {MAX_RULES} characters")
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
