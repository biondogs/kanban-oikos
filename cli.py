"""The `hermes kanban-oikos` commands."""

from __future__ import annotations

import json
import sys
import time
from collections import Counter

from . import guidance_cli, systems
from .api import ServerError
from .banks import (
    CONFIG_FILENAME,
    PLUGIN,
    ConfigError,
    read_config,
    resolve_bank,
    save_config,
    shared_dir,
)
from .guidance import Guidance, GuidanceError, guided_boards
from .records import missed_cards, pinned_board
from .systems import Space

# Consecutive failures after which `sync` takes the server for down.
SYNC_FAILURE_LIMIT = 3
CHECK_DAYS = 30


def setup(parser) -> None:
    commands = parser.add_subparsers(dest="oikos_cmd", required=True)

    def command(name, run, help):
        p = commands.add_parser(name, help=help)
        p.set_defaults(oikos_run=run)
        return p

    command("show", _show, "print the board -> bank mapping")
    p = command("set-board", _set_board, "set a board's bank")
    p.add_argument("board")
    p.add_argument("bank")
    p.add_argument("--system", choices=systems.NAMES, help="the memory system that keeps the cards; without it, unchanged or hindsight")
    command("unset-board", _unset_board, "remove a board's bank").add_argument("board")
    p = command("set-default", _set_default, "set the bank of every unmapped board")
    p.add_argument("bank")
    p.add_argument("--system", choices=systems.NAMES)
    p = command("sync", _sync, "save finished and blocked cards that have no receipt")
    p.add_argument("--board", help="only this board")
    p.add_argument("--dry-run", action="store_true", help="list the cards, send nothing")
    p.add_argument("--all", action="store_true", help="include cards finished before the board was mapped")
    command("check", _check, "check the banks, rules and skills, and the profiles that work the boards")
    guidance_cli.setup(command)


def handle(args) -> int:
    try:
        return args.oikos_run(args, read_config(shared_dir()) or {"boards": {}})
    except (ConfigError, GuidanceError) as exc:
        return _fail(str(exc))


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 1


def _show(args, config: dict) -> int:
    print(json.dumps(config, indent=2))
    return 0


def _save(config: dict) -> int:
    save_config(shared_dir(), config)
    print(f"saved {shared_dir() / CONFIG_FILENAME}")
    return 0


def _with_bank(entry: dict, args) -> dict:
    """A new bank or system restarts the mapping time; repeating the same ones keeps it."""
    new = {**entry, "bank": args.bank.strip(), **({"system": args.system} if args.system else {})}
    if not new["bank"]:
        raise ConfigError("bank must not be empty")
    space = Space.of(new)
    system = systems.get(space.system)
    if system and (problem := system.name_problem(space.name)):
        raise ConfigError(problem)
    if entry and Space.of(entry) == space:
        return entry
    return {k: v for k, v in new.items() if k != "mapped_at"}


def _set_board(args, config: dict) -> int:
    board = args.board.strip().lower()
    if not board:
        return _fail("board must not be empty")
    config["boards"][board] = _with_bank(config["boards"].get(board, {}), args)
    return _save(config)


def _set_default(args, config: dict) -> int:
    config["default"] = _with_bank(config.get("default", {}), args)
    return _save(config)


def _unset_board(args, config: dict) -> int:
    if config["boards"].pop(args.board.strip().lower(), None) is None:
        return _fail(f"board {args.board!r} is not mapped")
    return _save(config)


def _existing_boards() -> list[str]:
    from hermes_cli.kanban_db import list_boards

    return [b["slug"] for b in list_boards(include_archived=False)]


def _boards_with_a_bank(config: dict) -> list[str]:
    """Existing boards that are mapped or, with a default, every active one."""
    return [b for b in _existing_boards() if resolve_bank(config, b)]


def _sync(args, config: dict) -> int:
    boards = _boards_with_a_bank(config)
    if pinned := pinned_board():
        boards = [b for b in boards if b == pinned]
    if args.board:
        boards = [b for b in boards if b == args.board.strip().lower()]
        if not boards:
            return _fail(f"board {args.board!r} does not exist, has no bank, or is not this worker's board")
    saved = failed = 0
    unusable, in_a_row = set(), Counter()
    for board in boards:
        settings = resolve_bank(config, board)
        space = Space.of(settings)
        if in_a_row[space.system] == SYNC_FAILURE_LIMIT:
            continue
        server = None if args.dry_run else systems.server(space.system)
        if server is None and not args.dry_run:
            unusable.add(space.system)
            print(f"{board}: this profile has no usable {space.system} server; run sync with -p for one that has", file=sys.stderr)
            continue
        since = 0 if args.all else settings.get("mapped_at")
        if since is None:
            print(f"{board}: mapping time unknown; run set-board again, or use --all", file=sys.stderr)
            continue
        for card in missed_cards(board, since, time.time(), space if args.all else None):
            if args.dry_run:
                print(f"{board} {card.task.id} {card.outcome} -> {space}")
                continue
            if card.save(server, space):
                saved += 1
                in_a_row[space.system] = 0
                continue
            failed += 1
            in_a_row[space.system] += 1
            if in_a_row[space.system] == SYNC_FAILURE_LIMIT:
                print(f"{space.system}: stopped after {SYNC_FAILURE_LIMIT} failures in a row", file=sys.stderr)
                break
    if not args.dry_run:
        print(f"saved {saved}, failed {failed}")
    return 1 if failed or unusable else 0


def _check(args, config: dict) -> int:
    existing, guided = _existing_boards(), guided_boards()
    boards = sorted({*config["boards"], *_boards_with_a_bank(config), *guided})
    if not boards:
        return _fail("no board is mapped, and none has rules or skills")
    missing = 0
    for board in boards:
        settings = resolve_bank(config, board)
        space = Space.of(settings) if settings else None
        print(f"{board} -> {space or 'no bank'}")
        homes = {name: _profile_home(name) for name in (_recent_assignees(board) if board in existing else [])}
        problems = [_space_problem(space, [home for home in homes.values() if home])] if space else []
        if board in guided:
            problems += _check_guidance(Guidance(board))
        if board not in existing:
            problems.append("the board does not exist")
        for profile, home in homes.items():
            if home is None:
                print(f"  note     {profile}: not a profile on this machine, so not checked")
                continue
            found, notes = _inspect_profile(home, space)
            problems += [f"profile {profile}: {p}" for p in found]
            for note in notes:
                print(f"  note     profile {profile}: {note}")
            if not found:
                print(f"  ok       profile {profile}")
        for problem in filter(None, problems):
            missing += 1
            print(f"  MISSING  {problem}")
    return 1 if missing else 0


def _check_guidance(guidance: Guidance) -> list[str]:
    problems = guidance.problems()
    if not problems:
        skills, full = guidance.skills()[0], guidance.in_full()[0]
        print(f"  ok       rules ({len(guidance.rules())} characters), {len(skills)} skill{'s' * (len(skills) != 1)}, "
              f"{len(full)} always on")
    return problems


def _space_problem(space: Space, homes: list[str]) -> str | None:
    """Look for the space with the settings of the active profile or, when it does not use that system, of *homes*."""
    from agent.runtime_scope import bind_profile_scope

    if systems.get(space.system) is None:
        return f"unknown memory system {space.system!r}"
    server = systems.server(space.system)
    for home in homes:
        if server is None:
            with bind_profile_scope(home):
                server = systems.server(space.system)
    if server is None:
        return f"bank not checked: no profile here has a usable {space.system} server"
    try:
        found = server.exists(space.name)
    except ServerError as exc:
        return f"bank not checked: {exc}"
    if found is None:
        print(f"  note     {space.system} does not tell whether {space.name!r} exists; the first record creates it")
    return "the bank does not exist on the server" if found is False else None


def _recent_assignees(board: str) -> list[str]:
    from hermes_cli.kanban_db import list_tasks
    from hermes_cli.kanban_db_connect import connect_closing

    since = time.time() - CHECK_DAYS * 86400
    with connect_closing(board=board) as conn:
        tasks = list_tasks(conn, include_archived=True)
    return sorted({t.assignee for t in tasks
                   if t.assignee and max(t.created_at or 0, t.started_at or 0, t.completed_at or 0) >= since})


def _profile_home(name: str) -> str | None:
    """None for an assignee that is no profile here: a person or an outside agent."""
    from hermes_cli.profiles import resolve_profile_env

    try:
        return resolve_profile_env(name)
    except (FileNotFoundError, ValueError):
        return None


def _inspect_profile(home: str, space: Space | None) -> tuple[list[str], list[str]]:
    """What is broken in this profile for a board with or without a bank, and what is only worth knowing."""
    from agent.runtime_scope import bind_profile_scope
    from hermes_cli.config import load_config
    from hermes_constants import get_hermes_home

    with bind_profile_scope(home):
        plugins, folder = load_config().get("plugins") or {}, get_hermes_home() / "plugins"
        provider = systems.provider()
        system = systems.get(provider)
        problems = [f"{name} is not installed" for name in (PLUGIN, *([provider] if system and space else []))
                    if not (folder / name / "plugin.yaml").exists()]
        if PLUGIN not in (plugins.get("enabled") or []) or PLUGIN in (plugins.get("disabled") or []):
            problems.append(f"{PLUGIN} is not enabled")
        if space is None:
            return problems, []
        if systems.server(space.system) is None:
            problems.append(f"card records cannot be sent to {space.system} with this profile's settings")
        if provider != space.system:
            uses = f"its memory system is {provider}" if provider else "it uses no memory system"
            note = f"{uses}, so the agent cannot read the board's records in {space.system}"
            notes = [note if problems else f"{note}; its cards are still saved"]
            if system and (problem := system.name_problem(space.name)):
                notes.append(f"while it works these cards it keeps its own memory: {problem}")
            return problems, notes
        notes = system.notes()
        if plugins.get("isolation") == "host":
            notes.append("plugins.isolation: host keeps the plugin from choosing the bank")
    return problems, notes
