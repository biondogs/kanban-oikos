"""The `hermes kanban-oikos` commands."""

from __future__ import annotations

import json
import sys
import time

from .api import ServerError
from .banks import CONFIG_FILENAME, PLUGIN, ConfigError, read_config, resolve_bank, save_config, shared_dir
from .hindsight import Hindsight, bank_overrides
from .records import missed_cards, pinned_board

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
    command("unset-board", _unset_board, "remove a board's bank").add_argument("board")
    command("set-default", _set_default, "set the bank of every unmapped board").add_argument("bank")
    p = command("sync", _sync, "save finished and blocked cards that have no receipt")
    p.add_argument("--board", help="only this board")
    p.add_argument("--dry-run", action="store_true", help="list the cards, send nothing")
    p.add_argument("--all", action="store_true", help="include cards finished before the board was mapped")
    command("check", _check, "check the banks, and the profiles that work the mapped boards")


def handle(args) -> int:
    try:
        return args.oikos_run(args, read_config(shared_dir()) or {"boards": {}})
    except ConfigError as exc:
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


def _with_bank(entry: dict, bank: str) -> dict:
    """A new bank restarts the mapping time; repeating the same one keeps it."""
    if entry.get("bank") == bank:
        return entry
    return {**{k: v for k, v in entry.items() if k != "mapped_at"}, "bank": bank}


def _set_board(args, config: dict) -> int:
    board, bank = args.board.strip().lower(), args.bank.strip()
    if not board or not bank:
        return _fail("board and bank must not be empty")
    config["boards"][board] = _with_bank(config["boards"].get(board, {}), bank)
    return _save(config)


def _set_default(args, config: dict) -> int:
    bank = args.bank.strip()
    if not bank:
        return _fail("bank must not be empty")
    config["default"] = _with_bank(config.get("default", {}), bank)
    return _save(config)


def _unset_board(args, config: dict) -> int:
    if config["boards"].pop(args.board.strip().lower(), None) is None:
        return _fail(f"board {args.board!r} is not mapped")
    return _save(config)


def _boards_with_a_bank(config: dict) -> list[str]:
    """Existing boards that are mapped or, with a default, every active one."""
    from hermes_cli.kanban_db import list_boards

    existing = [b["slug"] for b in list_boards(include_archived=False)]
    return [b for b in existing if resolve_bank(config, b)]


def _sync(args, config: dict) -> int:
    boards = _boards_with_a_bank(config)
    if pinned := pinned_board():
        boards = [b for b in boards if b == pinned]
    if args.board:
        boards = [b for b in boards if b == args.board.strip().lower()]
        if not boards:
            return _fail(f"board {args.board!r} does not exist, has no bank, or is not this worker's board")
    server = None if args.dry_run else Hindsight.for_active_profile()
    if server is None and not args.dry_run:
        return _fail("no usable Hindsight server in this profile")
    saved = failed = in_a_row = 0
    for board in boards:
        settings = resolve_bank(config, board)
        since = 0 if args.all else settings.get("mapped_at")
        if since is None:
            print(f"{board}: mapping time unknown; run set-board again, or use --all", file=sys.stderr)
            continue
        for card in missed_cards(board, since, time.time(), settings["bank"] if args.all else None):
            if args.dry_run:
                print(f"{board} {card.task.id} {card.outcome} -> {settings['bank']}")
                continue
            if card.save(server, settings["bank"]):
                saved, in_a_row = saved + 1, 0
                continue
            failed, in_a_row = failed + 1, in_a_row + 1
            if in_a_row == SYNC_FAILURE_LIMIT:
                return _fail(f"saved {saved}; stopped after {in_a_row} failures in a row")
    if not args.dry_run:
        print(f"saved {saved}, failed {failed}")
    return 1 if failed else 0


def _check(args, config: dict) -> int:
    active = _boards_with_a_bank(config)
    boards = sorted({*config["boards"], *active})
    if not boards:
        return _fail("no board is mapped")
    server = Hindsight.for_active_profile()
    missing = 0
    for board in boards:
        bank = resolve_bank(config, board)["bank"]
        print(f"{board} -> {bank}")
        problems = [_bank_problem(server, bank)]
        if board in active:
            for profile in _recent_assignees(board):
                home = _profile_home(profile)
                if home is None:
                    print(f"  note     {profile}: not a profile on this machine, so not checked")
                    continue
                found, notes = _inspect_profile(home)
                problems += [f"profile {profile}: {p}" for p in found]
                for note in notes:
                    print(f"  note     profile {profile}: {note}")
                if not found:
                    print(f"  ok       profile {profile}")
        else:
            problems.append("the board does not exist")
        for problem in filter(None, problems):
            missing += 1
            print(f"  MISSING  {problem}")
    return 1 if missing else 0


def _bank_problem(server: Hindsight | None, bank: str) -> str | None:
    if server is None:
        return "bank not checked: no usable Hindsight server in this profile"
    try:
        return None if server.has_bank(bank) else "the bank does not exist on the server"
    except ServerError as exc:
        return f"bank not checked: {exc}"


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


def _inspect_profile(home: str) -> tuple[list[str], list[str]]:
    """What is broken in this profile, and what is only worth knowing."""
    from agent.runtime_scope import bind_profile_scope
    from hermes_cli.config import load_config
    from hermes_constants import get_hermes_home

    with bind_profile_scope(home):
        config, folder = load_config(), get_hermes_home() / "plugins"
        plugins = config.get("plugins") or {}
        uses_hindsight = (config.get("memory") or {}).get("provider") == "hindsight"
        problems = [f"{name} is not installed" for name in (PLUGIN, *(["hindsight"] if uses_hindsight else []))
                    if not (folder / name / "plugin.yaml").exists()]
        if PLUGIN not in (plugins.get("enabled") or []) or PLUGIN in (plugins.get("disabled") or []):
            problems.append(f"{PLUGIN} is not enabled")
        if Hindsight.for_active_profile() is None:
            problems.append("card records cannot be sent with its Hindsight mode or without a key")
        if not uses_hindsight:
            note = "hindsight is not its memory provider, so the agent cannot read the board's bank"
            return problems, [note if problems else f"{note}; its cards are still saved"]
        notes = [f"{setting} takes precedence over the board's bank" for setting in bank_overrides()]
        if plugins.get("isolation") == "host":
            notes.append("plugins.isolation: host keeps the plugin from choosing the bank")
    return problems, notes
