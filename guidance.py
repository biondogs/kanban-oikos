"""A board's own rules and skills: what every agent that works one of its cards is told.

Plain files in <kanban home>/plugin-data/kanban-oikos/boards/<board>/:

    rules.md                  part of the instructions of every worker of the board
    skills/<name>/SKILL.md    offered to them, to read when useful
    skills.json               {"always": [names]}: skills that every worker gets in full

A worker reads them when it starts, so a change applies to the next card.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated
from urllib.parse import quote, unquote

from hermes_sdk import HookContext, Plugin, ToolCall, ToolError, turn
from hermes_sdk.hooks import AddContext, TurnInput
from pydantic import Field

from . import host
from .banks import shared_dir, write_json, write_text

logger = logging.getLogger(__name__)

# All plugins' prompt sections of a session share one limit of at least 8,000 characters.
MAX_RULES = 3_700
MAX_ALWAYS = 9_000
MAX_SKILL = 50_000
MAX_DESCRIPTION = 200
SKILL_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


class GuidanceError(ValueError):
    """Rules, a skill or a suggestion that cannot be used. The message is for the operator or the agent."""


@dataclass(frozen=True)
class Skill:
    name: str
    path: Path
    text: str
    description: str


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise GuidanceError(f"cannot read {path} ({type(exc).__name__})") from exc


def parse_skill(name: str, path: Path, text: str) -> Skill:
    if not SKILL_NAME.fullmatch(name):
        raise GuidanceError(f"skill name {name!r} may hold only letters, digits, - and _")
    description = _description(text)
    if not description:
        raise GuidanceError(f"skill {name!r} has no front matter with a description")
    if len(text) > MAX_SKILL:
        raise GuidanceError(f"skill {name!r} has more than {MAX_SKILL} characters")
    return Skill(name, path, text, description)


def _description(text: str) -> str:
    """The description in a skill's front matter, on one line; "" when there is none."""
    front = re.match(r"\ufeff?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", text, re.DOTALL)
    found = front and re.search(r"^description:[ \t]*(?:[>|][+-]?[ \t]*$)?(.*(?:\n[ \t]+.*)*)", front[1], re.MULTILINE)
    value = " ".join(found[1].split()) if found else ""
    return value[1:-1].strip() if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'" else value


@dataclass(frozen=True)
class Guidance:
    """The files of one board."""

    board: str

    @property
    def folder(self) -> Path:
        return boards_dir() / quote(self.board, safe="")

    @property
    def rules_path(self) -> Path:
        return self.folder / "rules.md"

    def rules(self) -> str:
        return read_text(self.rules_path).strip() if self.rules_path.exists() else ""

    def set_rules(self, text: str) -> None:
        text = text.strip()
        if not text:
            raise GuidanceError("the rules are empty; use --clear to remove them")
        if len(text) > MAX_RULES:
            raise GuidanceError(f"the rules would have {len(text)} characters; the limit is {MAX_RULES}")
        write_text(self.rules_path, text + "\n")

    def skills(self) -> tuple[list[Skill], list[str]]:
        """The usable skills, and what is wrong with the others."""
        found, problems = [], []
        for folder in sorted(p for p in (self.folder / "skills").glob("*") if p.is_dir() and not p.name.startswith(".")):
            path = folder / "SKILL.md"
            try:
                found.append(parse_skill(folder.name, path, read_text(path)))
            except GuidanceError as exc:
                problems.append(str(exc))
        return found, problems

    def skill(self, name: str) -> Skill:
        for skill in self.skills()[0]:
            if skill.name == name:
                return skill
        raise GuidanceError(f"board {self.board!r} has no usable skill {name!r}")

    def always(self) -> list[str]:
        """The names marked as always on. A broken list marks nothing."""
        path = self.folder / "skills.json"
        if not path.exists():
            return []
        try:
            names = json.loads(read_text(path))["always"]
        except (ValueError, KeyError, TypeError) as exc:
            raise GuidanceError(f"cannot read {path} ({type(exc).__name__})") from exc
        if not isinstance(names, list):
            raise GuidanceError(f"{path}: 'always' is not a list")
        return [str(name) for name in names]

    def set_always(self, name: str, on: bool) -> None:
        names = [n for n in self.always() if n != name]
        write_json(self.folder / "skills.json", {"always": sorted([*names, name] if on else names)})

    def add_skill(self, name: str, source: Path) -> Skill:
        """Copy the folder *source* in as skill *name*, in place of an earlier one."""
        skill = parse_skill(name, source / "SKILL.md", read_text(source / "SKILL.md"))
        skills = self.folder / "skills"
        skills.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=skills, prefix=".") as staging:
            new = Path(staging) / "new"
            shutil.copytree(source, new)
            if (skills / name).exists():
                os.replace(skills / name, Path(staging) / "old")
            os.replace(new, skills / name)
        return skill

    def remove_skill(self, name: str) -> None:
        if not SKILL_NAME.fullmatch(name) or not (self.folder / "skills" / name).is_dir():
            raise GuidanceError(f"board {self.board!r} has no skill {name!r}")
        shutil.rmtree(self.folder / "skills" / name)
        self.set_always(name, False)

    def in_full(self) -> tuple[list[Skill], list[str]]:
        """The always-on skills that fit together, and what is wrong with the others."""
        skills = {s.name: s for s in self.skills()[0]}
        chosen, problems, size = [], [], 0
        for name in self.always():
            if name not in skills:
                problems.append(f"skill {name!r} is marked as always on but cannot be used")
            elif (size := size + len(skills[name].text)) > MAX_ALWAYS:
                problems.append(f"skill {name!r} is only offered: the always-on skills together exceed {MAX_ALWAYS} characters")
                size -= len(skills[name].text)
            else:
                chosen.append(skills[name])
        return chosen, problems

    def problems(self) -> list[str]:
        """Everything that keeps a worker from getting this guidance as written."""
        found = self.skills()[1]
        try:
            if len(self.rules()) > MAX_RULES:
                found.append(f"the rules have more than {MAX_RULES} characters, so workers get only the beginning")
        except GuidanceError as exc:
            found.append(str(exc))
        try:
            found += self.in_full()[1]
        except GuidanceError as exc:
            found.append(str(exc))
        return found


def boards_dir() -> Path:
    return shared_dir() / "boards"


def guided_boards() -> list[str]:
    """Boards that have rules or skills."""
    return sorted(unquote(p.name) for p in boards_dir().glob("*") if (p / "rules.md").exists() or any(p.glob("skills/*/")))


def in_worker() -> bool:
    return bool(os.environ.get("HERMES_KANBAN_TASK"))


@dataclass(frozen=True)
class Given:
    """What this worker's requests carry: its board's rules and list of skills, and the skills in full."""

    instructions: str = ""
    every_turn: str = ""
    board: str = ""


given = Given()
group = Plugin()


def load() -> None:
    """Read the guidance of this worker's board. Nothing here may stop the worker."""
    global given
    given = _give(Guidance(os.environ.get("HERMES_KANBAN_BOARD", ""))) if in_worker() else Given()


@group.on(turn.before_start)
def add_skills(ctx: HookContext, event: TurnInput) -> AddContext | None:
    """Hermes adds this to the request only, not to the conversation, so every turn needs it."""
    return AddContext(given.every_turn) if given.every_turn else None


@group.tool(available=in_worker, toolset="kanban_oikos")
def kanban_board_skill(call: ToolCall, name: Annotated[str, Field(description="The skill's name, as your instructions list it.")]):
    """Read a skill of the kanban board you are working on. Your instructions list the board's skills."""
    try:
        with host.serving(call.services):
            skill = Guidance(given.board).skill(name)
    except GuidanceError as exc:
        return ToolError(str(exc))
    return {"name": skill.name, "content": skill.text, "folder": str(skill.path.parent)}


group.system_prompt_section("kanban-oikos.rules", lambda session: given.instructions)


def _give(guidance: Guidance) -> Given:
    board, parts, full = guidance.board, [], []
    try:
        if rules := guidance.rules():
            if len(rules) > MAX_RULES:
                _warn(board, f"the rules have more than {MAX_RULES} characters and were cut")
                rules = f"{rules[:MAX_RULES]}\n[cut; all rules: {guidance.rules_path}]"
            parts.append(f"Rules of the kanban board {board!r}. Follow them while you work its cards.\n\n{rules}")
    except GuidanceError as exc:
        _warn(board, exc)
    skills, problems = guidance.skills()
    if skills:
        lines = "\n".join(f"- {s.name}: {s.description[:MAX_DESCRIPTION]}" for s in skills)
        parts.append(f"Skills of the kanban board {board!r}. When one fits the card, read it first with the tool "
                     f"{kanban_board_skill.__name__}.\n\n{lines}")
    try:
        full, more = guidance.in_full()
        problems += more
    except GuidanceError as exc:
        problems.append(str(exc))
    for problem in problems:
        _warn(board, problem)
    return Given("\n\n".join(parts), "\n\n".join(
        f"Skill {s.name!r} of the kanban board {board!r}. Follow it while you work its cards.\n\n{s.text.strip()}"
        for s in full), board)


def _warn(board: str, problem: object) -> None:
    logger.warning("kanban-oikos: guidance of board %r: %s", board, problem)
