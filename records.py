"""One short record per finished or blocked card, saved to the bank of the card's board.

The plugin sends the record itself, so it does not depend on the agent's own memory settings. Nothing
here may affect the card: a failure logs one warning, without the key or any card text.
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote

from . import systems
from .api import ServerError
from .banks import load_mapping, resolve_bank, shared_dir, write_json
from .systems import DEFAULT, Server, Space

if TYPE_CHECKING:
    from hermes_cli.kanban_db import Task

logger = logging.getLogger(__name__)

MAX_BODY = 2_000
MAX_SUMMARY = 6_000
CATCH_UP_LIMIT = 3
# A card closed this recently may still be on its way to the server from the process that closed it.
IN_FLIGHT_SECONDS = 60
# What Hermes records when a card is blocked: also for a repeated block (now in triage) and a dependency (in todo).
BLOCK_EVENTS = ("blocked", "block_loop_detected", "dependency_wait")


@dataclass(frozen=True)
class Closed:
    """A card as it was finished or blocked."""

    board: str
    task: Task
    outcome: str  # completed | blocked
    run_id: int | None
    text: str | None  # the summary, or the reason it is blocked

    def item(self) -> dict:
        from hermes_cli.kanban_db import redact_review_value

        # Redact before cutting: half a token is no longer recognised as one.
        def clean(value, limit=None):
            return redact_review_value(str(value or "")).strip()[:limit]

        task, agent = self.task, clean(self.task.assignee)
        label = "Summary" if self.outcome == "completed" else "Reason"
        head = (f"Board: {self.board}\nCard: {task.id}\nOutcome: {self.outcome}\n"
                f"Title: {clean(task.title)}\nAgent: {agent or 'none'}")
        parts = [head]
        if text := clean(self.text, MAX_SUMMARY):
            parts.append(f"{label}:\n{text}")
        if body := clean(task.body, MAX_BODY):
            parts.append(f"Card text:\n{body}")
        return {
            "content": "\n\n".join(parts),
            "document_id": f"kanban:{self.board}:{task.id}",
            "tags": [*([f"agent:{agent}"] if agent else []), f"board:{self.board}", "kanban"],
        }

    def _receipt_path(self) -> Path:
        return receipts_dir() / quote(self.board, safe="") / f"{quote(self.task.id, safe='')}.json"

    def has_receipt(self, space: Space | None) -> bool:
        """Whether this outcome was saved: to *space*, or with None to any the board had."""
        receipt = _read_receipt(self._receipt_path())
        return ((receipt.get("run_id"), receipt.get("outcome")) == (self.run_id, self.outcome)
                and space in (None, Space(receipt.get("system", DEFAULT), receipt.get("bank"))))

    def save(self, server: Server, space: Space) -> bool:
        """Send the record and write its receipt. False, with one warning, when either fails."""
        try:
            server.save(space.name, self.item())
            write_json(self._receipt_path(), {
                "board": self.board, "task_id": self.task.id, "run_id": self.run_id, "outcome": self.outcome,
                "system": space.system, "bank": space.name, "saved_at": time.time(),
            })
        except (ServerError, OSError) as exc:
            reason = exc if isinstance(exc, ServerError) else f"receipt not written: {type(exc).__name__}"
            logger.warning("kanban-oikos: card %s of board %r was not saved to bank %r (%s)",
                           self.task.id, self.board, str(space), reason)
            return False
        return True


def receipts_dir() -> Path:
    return shared_dir() / "receipts"


def _read_receipt(path: Path) -> dict:
    try:
        receipt = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return receipt if isinstance(receipt, dict) else {}


def last_receipts(count: int) -> list[dict]:
    found = [r for p in receipts_dir().glob("*/*.json") if (r := _read_receipt(p))]
    return sorted(found, key=lambda r: r.get("saved_at") or 0, reverse=True)[:count]


def _closed(conn, board: str, task) -> tuple[int, Closed] | None:
    """When and how *task* was finished or blocked, None while it is open."""
    from hermes_cli import kanban_db as kb

    if task.status in ("blocked", "triage", "todo"):
        moves = [e for e in kb.list_events(conn, task.id) if e.kind in (*BLOCK_EVENTS, "unblocked", "claimed", "gave_up")]
        # A card Hermes itself parked after repeated failures has no block of its own.
        if not moves or moves[-1].kind not in BLOCK_EVENTS:
            return None
        block = moves[-1]
        # Hermes also writes dependency_wait for an open card that merely got a parent; only a block has a kind.
        if block.kind == "dependency_wait" and "kind" not in (block.payload or {}):
            return None
        return block.created_at, Closed(board, task, "blocked", block.run_id, (block.payload or {}).get("reason") or "")
    if task.status not in ("done", "archived") or not task.completed_at:
        return None
    run = kb.latest_run(conn, task.id)
    if run is None or run.outcome != "completed":
        return task.completed_at, Closed(board, task, "completed", None, task.result or "")
    return task.completed_at, Closed(board, task, "completed", run.id, run.summary or task.result or "")


def missed_cards(board: str, since: float, until: float, space: Space | None = None) -> Iterator[Closed]:
    """Cards of *board* finished, or still blocked, in that time without a receipt (see has_receipt); oldest first.

    Each card is read again when its turn comes: sending the ones before it takes time, and another
    process may have closed or saved it since.
    """
    from hermes_cli.kanban_db import get_task, list_tasks
    from hermes_cli.kanban_db_connect import connect_closing

    def missed(conn, task) -> tuple[int, Closed] | None:
        found = _closed(conn, board, task) if task else None
        return found if found and since <= found[0] <= until and not found[1].has_receipt(space) else None

    with connect_closing(board=board) as conn:
        found = [m for task in list_tasks(conn, include_archived=True) if (m := missed(conn, task))]
        for _, card in sorted(found, key=lambda pair: pair[0]):
            if current := missed(conn, get_task(conn, card.task.id)):
                yield current[1]


def _find_card(reported: str, task_id: str):
    """(board, task) of a card that was just closed, None when no board holds it.

    kanban_complete(board=...) in a chat closes the card on that board, but Hermes reports the current one.
    """
    from hermes_cli.kanban_db import get_task, kanban_db_path, list_boards
    from hermes_cli.kanban_db_connect import connect_closing

    boards = [reported]
    if not pinned_board():
        boards += [b["slug"] for b in list_boards(include_archived=False) if b["slug"] != reported]
    for board in boards:
        if kanban_db_path(board=board).exists():
            with connect_closing(board=board) as conn:
                if task := get_task(conn, task_id):
                    return board, task
    return None


def on_card_closed(reported: str, task_id: str, outcome: str, run_id: int | None, text: str | None) -> None:
    """Save the card, then up to CATCH_UP_LIMIT earlier ones the server or a plugin-less profile missed."""
    config = load_mapping()
    if not config:
        return
    found = _find_card(reported, task_id)
    if found is None:
        logger.warning("kanban-oikos: card %s was not saved: no board holds it", task_id)
        return
    board, task = found
    settings = resolve_bank(config, board)
    space = Space.of(settings) if settings else None
    server = systems.server(space.system) if space else None
    if settings is None or server is None:
        return
    if outcome == "completed":
        text = text or task.result
    since = settings.get("mapped_at")
    if not Closed(board, task, outcome, run_id, text or "").save(server, space) or since is None:
        return
    for card in islice(missed_cards(board, since, time.time() - IN_FLIGHT_SECONDS), CATCH_UP_LIMIT):
        if not card.save(server, space):
            return


def pinned_board() -> str | None:
    """In a worker every board name opens the worker's own database, so only that board may be read."""
    return os.environ.get("HERMES_KANBAN_BOARD") if os.environ.get("HERMES_KANBAN_TASK") else None
