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
from urllib.parse import quote

from . import host, systems
from .api import ServerError
from .banks import load_mapping, resolve_bank, shared_dir, write_json
from .systems import DEFAULT, Server, Space

logger = logging.getLogger(__name__)

MAX_BODY = 2_000
MAX_SUMMARY = 6_000
CATCH_UP_LIMIT = 3
# A card closed this recently may still be on its way to the server from the process that closed it.
IN_FLIGHT_SECONDS = 60
# What Hermes records when a card is blocked: also for a repeated block (now in triage) and a dependency (in todo).
BLOCK_EVENTS = ("blocked", "block_loop_detected", "dependency_wait")
BLOCKED_STATUSES = ("blocked", "triage", "todo")
FINISHED_STATUSES = ("done", "archived")


@dataclass(frozen=True)
class Closed:
    """A card as it was finished or blocked."""

    board: str
    task: dict  # as `hermes kanban show --json` prints it
    outcome: str  # completed | blocked
    run_id: int | None
    text: str | None  # the summary, or the reason it is blocked

    def item(self) -> dict:
        # Redact before cutting: half a token is no longer recognised as one.
        def clean(value, limit=None):
            return host.redact(str(value or "")).strip()[:limit]

        task, agent = self.task, clean(self.task["assignee"])
        label = "Summary" if self.outcome == "completed" else "Reason"
        head = (f"Board: {self.board}\nCard: {task['id']}\nOutcome: {self.outcome}\n"
                f"Title: {clean(task['title'])}\nAgent: {agent or 'none'}")
        parts = [head]
        if text := clean(self.text, MAX_SUMMARY):
            parts.append(f"{label}:\n{text}")
        if body := clean(task["body"], MAX_BODY):
            parts.append(f"Card text:\n{body}")
        return {
            "content": "\n\n".join(parts),
            "document_id": f"kanban:{self.board}:{task['id']}",
            "tags": [*([f"agent:{agent}"] if agent else []), f"board:{self.board}", "kanban"],
        }

    def has_receipt(self, space: Space | None) -> bool:
        """Whether this outcome was saved: to *space*, or with None to any the board had."""
        receipt = _read_receipt(_receipt_path(self.board, self.task["id"]))
        return receipt.get("run_id") == self.run_id and _receipt_covers(receipt, self.outcome, space)

    def save(self, server: Server, space: Space) -> bool:
        """Send the record and write its receipt. False, with one warning, when either fails."""
        try:
            server.save(space.name, self.item())
            write_json(_receipt_path(self.board, self.task["id"]), {
                "board": self.board, "task_id": self.task["id"], "run_id": self.run_id, "outcome": self.outcome,
                "system": space.system, "bank": space.name, "saved_at": time.time(),
            })
        except (ServerError, OSError) as exc:
            reason = exc if isinstance(exc, ServerError) else f"receipt not written: {type(exc).__name__}"
            logger.warning("kanban-oikos: card %s of board %r was not saved to bank %r (%s)",
                           self.task["id"], self.board, str(space), reason)
            return False
        return True


def receipts_dir() -> Path:
    return shared_dir() / "receipts"


def _receipt_path(board: str, card_id: str) -> Path:
    return receipts_dir() / quote(board, safe="") / f"{quote(card_id, safe='')}.json"


def _read_receipt(path: Path) -> dict:
    try:
        receipt = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return receipt if isinstance(receipt, dict) else {}


def last_receipts(count: int) -> list[dict]:
    found = [r for p in receipts_dir().glob("*/*.json") if (r := _read_receipt(p))]
    return sorted(found, key=lambda r: r.get("saved_at") or 0, reverse=True)[:count]


def _receipt_covers(receipt: dict, outcome: str, space: Space | None) -> bool:
    return (receipt.get("outcome") == outcome
            and space in (None, Space(receipt.get("system", DEFAULT), receipt.get("bank"))))


def _saved_since(board: str, card_id: str, outcome: str, space: Space | None, when: float) -> bool:
    """What a receipt tells without a look at the card."""
    receipt = _read_receipt(_receipt_path(board, card_id))
    return _receipt_covers(receipt, outcome, space) and (receipt.get("saved_at") or 0) >= when


def _closed(board: str, shown: dict) -> tuple[int, Closed] | None:
    """When and how a card was finished or blocked, None while it is open."""
    task = shown["task"]
    if task["status"] in BLOCKED_STATUSES:
        moves = [e for e in shown["events"] if e["kind"] in (*BLOCK_EVENTS, "unblocked", "claimed", "gave_up")]
        # A card Hermes itself parked after repeated failures has no block of its own.
        if not moves or moves[-1]["kind"] not in BLOCK_EVENTS:
            return None
        block, payload = moves[-1], moves[-1]["payload"] or {}
        # Hermes also writes dependency_wait for an open card that merely got a parent; only a block has a kind.
        if block["kind"] == "dependency_wait" and "kind" not in payload:
            return None
        return block["created_at"], Closed(board, task, "blocked", block["run_id"], payload.get("reason") or "")
    if task["status"] not in FINISHED_STATUSES or not task["completed_at"]:
        return None
    run = shown["runs"][-1] if shown["runs"] else None
    if run is None or run["outcome"] != "completed":
        return task["completed_at"], Closed(board, task, "completed", None, task["result"] or "")
    return task["completed_at"], Closed(board, task, "completed", run["id"], run["summary"] or task["result"] or "")


def missed_cards(board: str, since: float, until: float, space: Space | None = None, *, quick: bool = False) -> Iterator[Closed]:
    """Cards of *board* finished, or still blocked, in that time without a receipt (see has_receipt); oldest first.

    Each card is read again when its turn comes: sending the ones before it takes time, and another process may have closed
    or saved it since. Reading one takes a command, and only that tells when a card was blocked. *quick* leaves out what
    is rarely missed: cards blocked again, and those blocked by a dependency.
    """
    def missed(card_id: str) -> tuple[int, Closed] | None:
        found = _closed(board, host.card(board, card_id))
        return found if found and since <= found[0] <= until and not found[1].has_receipt(space) else None

    waiting = []
    for task in host.cards(board):
        card_id, when = task["id"], task["completed_at"]
        if task["status"] in FINISHED_STATUSES:
            if when and since <= when <= until and not _saved_since(board, card_id, "completed", space, when):
                waiting.append((when, card_id))
        elif quick:
            if task["status"] == "blocked" and not _saved_since(board, card_id, "blocked", space, 0) and (found := missed(card_id)):
                waiting.append((found[0], card_id))
        elif task["status"] in BLOCKED_STATUSES and (found := missed(card_id)):
            waiting.append((found[0], card_id))
    for _, card_id in sorted(waiting):
        if current := missed(card_id):
            yield current[1]


def _find_card(reported: str, card_id: str) -> tuple[str, dict] | None:
    """(board, task) of a card that was just closed, None when no board holds it.

    kanban_complete(board=...) in a chat closes the card on that board, but Hermes reports the current one.
    """
    def look(board: str) -> dict | None:
        try:
            return host.card(board, card_id)["task"]
        except host.HermesError:  # also what Hermes answers for a card that is not on the board
            return None

    if task := look(reported):
        return reported, task
    others = [b for b in host.boards() if b != reported] if pinned_board() is None else []
    return next(((board, task) for board in others if (task := look(board))), None)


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
        text = text or task["result"]
    since = settings.get("mapped_at")
    if not Closed(board, task, outcome, run_id, text or "").save(server, space) or since is None:
        return
    try:
        for card in islice(missed_cards(board, since, time.time() - IN_FLIGHT_SECONDS, quick=True), CATCH_UP_LIMIT):
            if not card.save(server, space):
                return
    except host.HermesError as exc:  # this card is saved; sync finds the others
        logger.info("kanban-oikos: did not look for missed cards of board %r: %s", board, exc)


def pinned_board() -> str | None:
    """The only board that may be read here, None for all.

    HERMES_KANBAN_DB makes every board name open one database. Hermes sets it for a worker, and the commands that the
    worker's agent runs inherit it, but not HERMES_KANBAN_TASK.
    """
    return os.environ.get("HERMES_KANBAN_BOARD", "") if os.environ.get("HERMES_KANBAN_DB") else None
