"""kanban-oikos: each kanban board uses, and saves its cards to, its own memory bank."""

from __future__ import annotations

import logging
import os

from hermes_sdk import HookContext, Plugin, SetupContext, kanban, session
from hermes_sdk.hooks import SessionStarted, TaskBlocked, TaskCompleted

from . import cli, guidance, suggestions, systems
from .banks import drop_inherited_pins, load_mapping, resolve_bank, warn_once
from .records import last_receipts, on_card_closed

logger = logging.getLogger(__name__)

plugin = Plugin()
# (board, bank) of this worker until it is logged. A worker's log files are set up after start(), so its session logs it.
_unlogged: list[tuple[str, str]] = []


@plugin.setup
def start(ctx: SetupContext) -> None:
    """Hermes calls this in a worker before it creates the memory provider."""
    chosen = _choose_worker_bank()
    _unlogged[:] = [chosen] if chosen else []
    guidance.load()


def _choose_worker_bank() -> tuple[str, str] | None:
    """Point this worker's memory session at its board's bank; (board, bank) when there is one.

    Hermes sets HERMES_KANBAN_TASK and HERMES_KANBAN_BOARD in the worker process before plugins load.
    """
    drop_inherited_pins()
    if not os.environ.get("HERMES_KANBAN_TASK"):
        return None
    board = os.environ.get("HERMES_KANBAN_BOARD", "")
    chosen = resolve_bank(load_mapping(), board)
    if not chosen:
        return None
    bank = chosen["bank"]
    # The agent uses its profile's memory system, whichever system keeps the board's records.
    provider = systems.provider()
    system = systems.get(provider)
    try:
        if system:
            if problem := system.name_problem(bank):
                raise systems.PinError(problem)
            system.pin(bank)
    except systems.PinError as exc:
        warn_once(f"the session of this worker does not use the memory of board {board!r}: {exc}")
        return None
    return (board, bank) if system else None


@plugin.on(session.started)
def log_choice(ctx: HookContext, event: SessionStarted) -> None:
    if _unlogged:
        logger.info("kanban-oikos: board %r uses bank %r", *_unlogged.pop())


@plugin.on(kanban.task.completed)
def card_completed(ctx: HookContext, event: TaskCompleted) -> None:
    _save(event, "completed", event.summary)


@plugin.on(kanban.task.blocked)
def card_blocked(ctx: HookContext, event: TaskBlocked) -> None:
    _save(event, "blocked", event.reason)


def _save(event: TaskCompleted | TaskBlocked, outcome: str, text: str | None) -> None:
    try:
        on_card_closed(event.board, event.task_id, outcome, event.run_id, text)
    except Exception as exc:  # the card is already closed; its text may be in the exception
        logger.warning("kanban-oikos: card %s was not saved (%s)", event.task_id, type(exc).__name__)


@plugin.tool(toolset="kanban_oikos")
def kanban_memory_bank():
    """Show the board -> memory-bank mapping, this session's bank and the last cards saved."""
    config, system = load_mapping(), systems.get(systems.provider())
    return {
        "enabled": config is not None,
        "default": (config or {}).get("default"),
        "boards": (config or {}).get("boards", {}),
        "session_bank": system.session_space() if system else None,
        "session_notes": system.notes() if system else [],
        "last_saved": last_receipts(5),
    }


for part in (guidance.group, suggestions.group, cli.group):
    plugin.include(part)
