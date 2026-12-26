"""kanban-oikos: each kanban board uses, and saves its cards to, its own memory bank."""

from __future__ import annotations

import json
import logging
import os

from . import cli, guidance, suggestions
from .banks import BANK_ENV, load_mapping, resolve_bank
from .records import bank_overrides, last_receipts, on_card_closed, session_bank

logger = logging.getLogger(__name__)

# The bank this plugin put in BANK_ENV, so a gateway or chat started by a worker can tell it from the operator's own.
CHOSEN_ENV = "KANBAN_OIKOS_CHOSEN"


def _choose_worker_bank() -> tuple[str, str] | None:
    """Point this worker's Hindsight session at its board's bank; (board, bank) when there is one.

    Hermes sets HERMES_KANBAN_TASK and HERMES_KANBAN_BOARD in the worker process before plugins load,
    and Hindsight prefers HINDSIGHT_BANK_ID over the bank in its config file.
    """
    inherited = os.environ.pop(CHOSEN_ENV, None)
    if inherited is not None and os.environ.get(BANK_ENV) == inherited:
        del os.environ[BANK_ENV]
    if not os.environ.get("HERMES_KANBAN_TASK"):
        return None
    board = os.environ.get("HERMES_KANBAN_BOARD", "")
    chosen = resolve_bank(load_mapping(), board)
    if not chosen:
        return None
    os.environ[BANK_ENV] = os.environ[CHOSEN_ENV] = chosen["bank"]
    return board, chosen["bank"]


def _log_once(chosen: tuple[str, str] | None):
    """A worker's log files are set up after register(), so the choice is logged from its session."""
    pending = [chosen] if chosen else []

    def hook(**fields):
        if pending:
            logger.info("kanban-oikos: board %r uses bank %r", *pending.pop())

    return hook


def _card_hook(outcome: str, text_field: str):
    def hook(board=None, task_id=None, run_id=None, **fields):
        try:
            on_card_closed(board, task_id, outcome, run_id, fields.get(text_field))
        except Exception as exc:  # the card is already closed; its text may be in the exception
            logger.warning("kanban-oikos: card %s was not saved (%s)", task_id, type(exc).__name__)

    return hook


def _status(params, **kwargs) -> str:
    config = load_mapping()
    return json.dumps({
        "enabled": config is not None,
        "default": (config or {}).get("default"),
        "boards": (config or {}).get("boards", {}),
        "session_bank": session_bank(),
        "session_bank_may_be_replaced_by": bank_overrides(),
        "last_saved": last_receipts(5),
    })


def register(ctx) -> None:
    ctx.register_hook("on_session_start", _log_once(_choose_worker_bank()))
    ctx.register_tool(
        name="kanban_memory_bank",
        toolset="kanban_oikos",
        schema={
            "name": "kanban_memory_bank",
            "description": "Show the board -> memory-bank mapping, this session's bank and the last cards saved.",
            "parameters": {"type": "object", "properties": {}},
        },
        handler=_status,
    )
    guidance.register(ctx)
    suggestions.register(ctx)
    ctx.register_hook("kanban_task_completed", _card_hook("completed", "summary"))
    ctx.register_hook("kanban_task_blocked", _card_hook("blocked", "reason"))
    ctx.register_cli_command("kanban-oikos", "manage per-board memory banks", cli.setup, cli.handle)
