"""The commands for a board's rules, skills and suggestions."""

from __future__ import annotations

from pathlib import Path

from .guidance import Guidance, GuidanceError, in_worker, read_text
from .suggestions import TOOL, approve, find_suggestion, suggestions


def setup(command) -> None:
    p = command("rules", _rules, "print, set or clear a board's rules")
    p.add_argument("board")
    change = p.add_mutually_exclusive_group()
    change.add_argument("--from", dest="source", metavar="FILE", help="use the text of this file")
    change.add_argument("--clear", action="store_true")
    command("skills", _skills, "list a board's skills").add_argument("board")
    p = command("add-skill", _add_skill, "copy a skill folder to a board, in place of an earlier one of that name")
    p.add_argument("board")
    p.add_argument("folder", help="a folder with a SKILL.md; its name becomes the skill's name")
    p.add_argument("--always", action="store_true", help="give it to every worker in full instead of offering it")
    p = command("set-skill", _set_skill, "offer a skill, or give it to every worker in full")
    p.add_argument("board")
    p.add_argument("name")
    p.add_argument("mode", choices=("offered", "always"))
    p = command("remove-skill", _remove_skill, "remove a skill from a board")
    p.add_argument("board")
    p.add_argument("name")
    command("suggestions", _suggestions, "list the rules and skills that agents suggest")
    p = command("approve", _approve, "put a suggestion into effect")
    p.add_argument("id")
    p.add_argument("--replace", action="store_true", help="replace a skill of the same name")
    command("reject", _reject, "delete a suggestion").add_argument("id")


def _for_change(board: str) -> Guidance:
    _operator_only()
    guidance = _guidance(board)
    if not guidance.board:
        raise GuidanceError("board must not be empty")
    return guidance


def _guidance(board: str) -> Guidance:
    return Guidance(board.strip().lower())


def _operator_only() -> None:
    if in_worker():
        raise GuidanceError(f"an agent that works a card cannot change rules or skills; it can suggest one with {TOOL}")


def _rules(args, config: dict) -> int:
    if args.clear:
        _for_change(args.board).rules_path.unlink(missing_ok=True)
        print("removed the rules")
    elif args.source:
        _for_change(args.board).set_rules(read_text(Path(args.source)))
        print("saved the rules; they apply to the next card")
    else:
        guidance = _guidance(args.board)
        print(guidance.rules() or f"board {guidance.board!r} has no rules")
    return 0


def _skills(args, config: dict) -> int:
    guidance = _guidance(args.board)
    skills, problems = guidance.skills()
    always = guidance.always()
    for skill in skills:
        print(f"{skill.name:<24} {'always' if skill.name in always else 'offered':<8} {skill.description}")
    for problem in problems:
        print(f"unusable: {problem}")
    if not skills and not problems:
        print(f"board {guidance.board!r} has no skills")
    return 0


def _add_skill(args, config: dict) -> int:
    guidance, source = _for_change(args.board), Path(args.folder).expanduser().resolve()
    skill = guidance.add_skill(source.name, source)
    guidance.set_always(skill.name, args.always)
    print(f"added the skill {skill.name!r}; it applies to the next card")
    return 0


def _set_skill(args, config: dict) -> int:
    guidance = _for_change(args.board)
    guidance.set_always(guidance.skill(args.name).name, args.mode == "always")
    print(f"skill {args.name!r} is now {args.mode}")
    return 0


def _remove_skill(args, config: dict) -> int:
    _for_change(args.board).remove_skill(args.name)
    print(f"removed the skill {args.name!r}")
    return 0


def _suggestions(args, config: dict) -> int:
    waiting = list(suggestions())
    for s in waiting:
        print(f"{s.id}  board {s.board}, card {s.task_id}: {s.kind}{f' {s.name}' if s.name else ''}")
        if s.reason:
            print(f"    reason: {s.reason}")
        print("".join(f"    | {line}\n" for line in s.text.splitlines()))
    if not waiting:
        print("no suggestion is waiting")
    return 0


def _approve(args, config: dict) -> int:
    _operator_only()
    print(approve(find_suggestion(args.id), args.replace))
    return 0


def _reject(args, config: dict) -> int:
    _operator_only()
    find_suggestion(args.id).path.unlink()
    print("deleted the suggestion")
    return 0
