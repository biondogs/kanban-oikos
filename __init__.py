"""kanban-oikos: each kanban board uses, and saves its cards to, its own memory bank."""

from __future__ import annotations

import logging
import os

from hermes_sdk import HookContext, Plugin, SetupContext, ToolCall, kanban, session
from hermes_sdk.hooks import SessionStarted, TaskBlocked, TaskCompleted

from . import cli, guidance, host, suggestions, systems
from .banks import drop_inherited_pins, load_mapping, resolve_bank, warn_once
from .records import last_receipts, on_card_closed

logger = logging.getLogger(__name__)

plugin = Plugin()
# (board, bank) of this worker until it is logged. A worker's log files are set up after start(), so its session logs it.
_unlogged: list[tuple[str, str]] = []


@plugin.setup
def start(ctx: SetupContext) -> None:
    """Hermes calls this in a worker before it creates the memory provider."""
    host.start(ctx.services)
    chosen = _choose_worker_bank()
    _unlogged[:] = [chosen] if chosen else []
    guidance.load()


def _choose_worker_bank() -> tuple[str, str] | None:
    """Point this worker's memory session at its board's bank; (board, bank) when there is one.

    Hermes sets HERMES_KANBAN_TASK and HERMES_KANBAN_BOARD in the worker process before plugins load. Which memory system the
    agent uses takes a command to find out, and loading must be quick, so this prepares every system.
    """
    drop_inherited_pins()
    if not os.environ.get("HERMES_KANBAN_TASK"):
        return None
    board = os.environ.get("HERMES_KANBAN_BOARD", "")
    chosen = resolve_bank(load_mapping(), board)
    if not chosen:
        return None
    bank = chosen["bank"]
    for system in map(systems.get, systems.NAMES):
        if system.name_problem(bank) is None:
            system.pin(bank)
    return board, bank


@plugin.on(session.started)
def log_choice(ctx: HookContext, event: SessionStarted) -> None:
    if not _unlogged:
        return
    board, bank = _unlogged.pop()
    with host.serving(ctx.services):
        system = systems.get(systems.provider())
        if system is None:
            return
        if problem := system.name_problem(bank) or system.problem(bank):
            warn_once(f"the session of this worker does not use the memory of board {board!r}: {problem}")
        else:
            logger.info("kanban-oikos: board %r uses bank %r", board, bank)


@plugin.on(kanban.task.completed)
def card_completed(ctx: HookContext, event: TaskCompleted) -> None:
    _save(ctx, event, "completed", event.summary)


@plugin.on(kanban.task.blocked)
def card_blocked(ctx: HookContext, event: TaskBlocked) -> None:
    _save(ctx, event, "blocked", event.reason)


def _save(ctx: HookContext, event: TaskCompleted | TaskBlocked, outcome: str, text: str | None) -> None:
    try:
        with host.serving(ctx.services):
            on_card_closed(event.board, event.task_id, outcome, event.run_id, text)
    except Exception as exc:  # the card is already closed; its text may be in the exception
        logger.warning("kanban-oikos: card %s was not saved (%s)", event.task_id, type(exc).__name__)


@plugin.tool(toolset="kanban_oikos")
def kanban_memory_bank(call: ToolCall):
    """Show the board -> memory-bank mapping, this session's bank and the last cards saved."""
    with host.serving(call.services):
        config, system = load_mapping(), systems.get(systems.provider())
        return {
            "enabled": config is not None,
            "default": (config or {}).get("default"),
            "boards": (config or {}).get("boards", {}),
            "session_bank": system.session_space() if system else None,
            "session_notes": system.notes() if system else [],
            "last_saved": last_receipts(5),
        }


plugin.skill("connect", "skills/connect/SKILL.md")
for part in (guidance.group, suggestions.group, cli.group):
    plugin.include(part)
