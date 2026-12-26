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
from urllib.parse import quote, unquote

from .banks import shared_dir, write_json, write_text

logger = logging.getLogger(__name__)

# Hermes 1.0.7 refuses a prompt section above 4,000 characters, and shortens hook text above 10,000.
MAX_RULES = 3_700
MAX_ALWAYS = 9_000
MAX_SKILL = 50_000
SKILL_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


class GuidanceError(ValueError):
    """Rules, a skill or a suggestion that cannot be used. The message is for the operator or the agent."""


@dataclass(frozen=True)
class Skill:
    name: str
    path: Path
    text: str
    frontmatter: dict

    @property
    def description(self) -> str:
        return " ".join(str(self.frontmatter["description"]).split())


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise GuidanceError(f"cannot read {path} ({type(exc).__name__})") from exc


def parse_skill(name: str, path: Path, text: str) -> Skill:
    from agent.skill_utils import parse_frontmatter

    if not SKILL_NAME.fullmatch(name):
        raise GuidanceError(f"skill name {name!r} may hold only letters, digits, - and _")
    frontmatter, _ = parse_frontmatter(text)
    if not str(frontmatter.get("description") or "").strip():
        raise GuidanceError(f"skill {name!r} has no front matter with a description")
    if len(text) > MAX_SKILL:
        raise GuidanceError(f"skill {name!r} has more than {MAX_SKILL} characters")
    return Skill(name, path, text, frontmatter)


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


def register(ctx) -> None:
    """Give this worker its board's guidance. Nothing here may stop the worker."""
    context = _give(ctx, Guidance(os.environ.get("HERMES_KANBAN_BOARD", ""))) if in_worker() else ""

    def add_context(**fields):
        # Hermes adds this to the request only, not to the conversation, so every turn needs it.
        return {"context": context} if context else None

    ctx.register_hook("pre_llm_call", add_context)


def _give(ctx, guidance: Guidance) -> str:
    """Register the rules and skills; the text of the always-on skills."""
    board = guidance.board
    try:
        if rules := guidance.rules():
            if len(rules) > MAX_RULES:
                _warn(board, f"the rules have more than {MAX_RULES} characters and were cut")
                rules = f"{rules[:MAX_RULES]}\n[cut; all rules: {guidance.rules_path}]"
            ctx.register_system_prompt_section(
                "kanban-oikos.rules", f"Rules of the kanban board {board!r}. Follow them while you work its cards.\n\n{rules}")
    except (GuidanceError, ValueError) as exc:
        _warn(board, exc)
    skills, problems = guidance.skills()
    for skill in skills:
        try:
            ctx.register_skill(skill.name, skill.path, skill.description, skill.frontmatter)
        except (OSError, ValueError) as exc:
            problems.append(f"skill {skill.name!r}: {exc}")
    full = []
    try:
        full, more = guidance.in_full()
        problems += more
    except GuidanceError as exc:
        problems.append(str(exc))
    for problem in problems:
        _warn(board, problem)
    return "\n\n".join(f"Skill {s.name!r} of the kanban board {board!r}. Follow it while you work its cards.\n\n{s.text.strip()}"
                       for s in full)


def _warn(board: str, problem: object) -> None:
    logger.warning("kanban-oikos: guidance of board %r: %s", board, problem)
