"""The `hermes kanban-oikos` commands."""

from __future__ import annotations

import json
import sys
import time
from collections import Counter
from collections.abc import Callable, Mapping
from types import SimpleNamespace

from hermes_sdk import CliArgument, CliContext, CliResult, Plugin
from hermes_sdk.commands import CliValue

from . import guidance_cli, host, systems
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
from .systems import DEFAULT, Space

# Consecutive failures after which `sync` takes the server for down.
SYNC_FAILURE_LIMIT = 3
CHECK_DAYS = 30
FOUND, UNKNOWN = "found", "unknown"


group = Plugin()


def command(name: str, run: Callable[[SimpleNamespace, dict], int], help: str, *arguments: CliArgument) -> None:
    """Declare `hermes kanban-oikos <name>`. *run* gets the values and the mapping, prints, and returns the exit code."""

    @group.cli_command(f"{PLUGIN} {name}", help, arguments=arguments)
    def handle(ctx: CliContext, values: Mapping[str, CliValue]) -> CliResult:
        try:
            with host.serving(ctx.services):
                return CliResult(status=run(SimpleNamespace(**values), read_config(shared_dir()) or {"boards": {}}))
        except (ConfigError, GuidanceError, host.HermesError) as exc:
            return CliResult(status=_fail(str(exc)))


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


def _boards_with_a_bank(config: dict) -> list[str]:
    """Existing boards that are mapped or, with a default, every active one."""
    return [b for b in host.boards() if resolve_bank(config, b)]


def _operator_only() -> None:
    """Hermes does not let the commands that a worker's agent runs list a board's cards."""
    if pinned_board() is not None:
        raise ConfigError("this command cannot run while working a card; the operator runs it")


def _sync(args, config: dict) -> int:
    _operator_only()
    boards = _boards_with_a_bank(config)
    if args.board:
        boards = [b for b in boards if b == args.board.strip().lower()]
        if not boards:
            return _fail(f"board {args.board!r} does not exist or has no bank")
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
                print(f"{board} {card.task['id']} {card.outcome} -> {space}")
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
    _operator_only()
    existing, guided = host.boards(), guided_boards()
    boards = sorted({*config["boards"], *_boards_with_a_bank(config), *guided})
    if not boards:
        return _fail("no board is mapped, and none has rules or skills")
    missing = 0
    for board in boards:
        settings = resolve_bank(config, board)
        space = Space.of(settings) if settings else None
        print(f"{board} -> {space or 'no bank'}")
        reports = {name: _report_of(name, space) if name in host.profiles() else None
                   for name in (_recent_assignees(board) if board in existing else [])}
        problems = [_space_problem(space, [r["bank"] for r in reports.values() if r])] if space else []
        if board in guided:
            problems += _check_guidance(Guidance(board))
        if board not in existing:
            problems.append("the board does not exist")
        for profile, report in reports.items():
            if report is None:
                print(f"  note     {profile}: not a profile on this machine, so not checked")
                continue
            problems += [f"profile {profile}: {p}" for p in report["problems"]]
            for note in report["notes"]:
                print(f"  note     profile {profile}: {note}")
            if not report["problems"]:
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


def _space_problem(space: Space, seen: list[str | None]) -> str | None:
    """What is wrong with the bank, as the active profile sees it or, when it does not use that system, another one."""
    if systems.get(space.system) is None:
        return f"unknown memory system {space.system!r}"
    found = next(filter(None, [_look_for(space), *seen]), None)
    if found is None:
        return f"bank not checked: no profile here has a usable {space.system} server"
    if found == UNKNOWN:
        print(f"  note     {space.system} does not tell whether {space.name!r} exists; the first record creates it")
    return found if found not in (FOUND, UNKNOWN) else None


def _look_for(space: Space) -> str | None:
    """FOUND, UNKNOWN or a problem; None when the active profile cannot use the system."""
    server = systems.server(space.system)
    if server is None:
        return None
    try:
        return {True: FOUND, False: "the bank does not exist on the server", None: UNKNOWN}[server.exists(space.name)]
    except ServerError as exc:
        return f"bank not checked: {exc}"


def _recent_assignees(board: str) -> list[str]:
    since = time.time() - CHECK_DAYS * 86400
    return sorted({c["assignee"] for c in host.cards(board)
                   if c["assignee"] and max(c["created_at"] or 0, c["started_at"] or 0, c["completed_at"] or 0) >= since})


def _report_of(profile: str, space: Space | None) -> dict:
    """What that profile says about itself. Only a profile that has this plugin enabled can answer."""
    if profile == host.active_profile():
        return _report(space)
    try:
        return host.hermes(PLUGIN, "profile", *(["--bank", space.name, "--system", space.system] if space else []), profile=profile)
    except host.HermesError as exc:
        problem = str(exc)
    try:
        status = next((p["status"] for p in host.hermes("plugins", "list", "--json", profile=profile) if p["name"] == PLUGIN), None)
        if status != "enabled":
            problem = f"{PLUGIN} is not {'installed' if status is None else 'enabled'}"
    except host.HermesError:
        pass
    return {"problems": [problem], "notes": [], "bank": None}


def _report(space: Space | None) -> dict:
    """What is broken in the active profile for a board with or without a bank, and what is only worth knowing."""
    if space is None or systems.get(space.system) is None:
        return {"problems": [], "notes": [], "bank": None}
    provider = systems.provider()
    system = systems.get(provider)
    problems, notes = [], []
    if system and not (host.home() / "plugins" / provider / "plugin.yaml").exists():
        problems.append(f"{provider} is not installed")
    if systems.server(space.system) is None:
        problems.append(f"card records cannot be sent to {space.system} with this profile's settings")
    unconnected = system and (system.name_problem(space.name) or system.problem(space.name))
    if provider != space.system:
        uses = f"its memory system is {provider}" if provider else "it uses no memory system"
        note = f"{uses}, so the agent cannot read the board's records in {space.system}"
        notes.append(note if problems else f"{note}; its cards are still saved")
        if unconnected:
            notes.append(f"while it works these cards it keeps its own memory: {unconnected}")
    else:
        if unconnected:
            problems.append(unconnected)
        notes += system.notes()
        if host.setting("plugins").get("isolation") == "host":
            notes.append("plugins.isolation: host keeps the plugin from choosing the bank")
    return {"problems": problems, "notes": notes, "bank": _look_for(space)}


def _profile(args, config: dict) -> int:
    print(json.dumps(_report(Space(args.system or DEFAULT, args.bank) if args.bank else None), indent=2))
    return 0


_BOARD, _BANK = CliArgument("board"), CliArgument("bank")
_SYSTEM = CliArgument("--system", "the memory system that keeps the cards; without it, unchanged or hindsight", choices=systems.NAMES)
command("show", _show, "print the board -> bank mapping")
command("set-board", _set_board, "set a board's bank", _BOARD, _BANK, _SYSTEM)
command("unset-board", _unset_board, "remove a board's bank", _BOARD)
command("set-default", _set_default, "set the bank of every unmapped board", _BANK, _SYSTEM)
command("sync", _sync, "save finished and blocked cards that have no receipt",
        CliArgument("--board", "only this board"),
        CliArgument("--dry-run", "list the cards, send nothing", flag=True),
        CliArgument("--all", "include cards finished before the board was mapped", flag=True))
command("check", _check, "check the banks, rules and skills, and the profiles that work the boards")
command("profile", _profile, "print as JSON what the active profile lacks for a bank; check asks every profile this way",
        CliArgument("--bank", "the board's bank"),
        CliArgument("--system", "the memory system of the bank; without it, hindsight", choices=systems.NAMES))
guidance_cli.declare(command)
