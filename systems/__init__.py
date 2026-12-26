"""The memory systems a board can use.

A board's memory is a *space* of such a system: a Hindsight bank, a mem0 user, and so on. Each module here knows one system:
how to point a worker's session at a space, and how to save a card record there.
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from typing import Protocol

from ..banks import warn_once

DEFAULT = "hindsight"
# The names are those of Hermes' memory plugins (memory.provider).
NAMES = ("hindsight", "holographic", "honcho", "mem0", "openviking", "supermemory")


@dataclass(frozen=True)
class Space:
    system: str
    name: str

    @classmethod
    def of(cls, settings: dict) -> Space:
        """The space of a board's mapping entry."""
        return cls(settings.get("system", DEFAULT), settings["bank"])

    def __str__(self) -> str:
        return self.name if self.system == DEFAULT else f"{self.name} ({self.system})"


class Server(Protocol):
    """Where the active profile's settings for a system lead."""

    def save(self, space: str, item: dict) -> None:
        """Store the record in place of an earlier one with the same document_id. Raises ServerError."""

    def exists(self, space: str) -> bool | None:
        """None when the system cannot tell an unknown space from an empty one. Raises ServerError."""


class System(Protocol):
    """What every module here provides, with these names at its top level."""

    TITLE: str

    def pin(self, space: str) -> None:
        """Point the sessions of this worker process at *space*, a name without a name_problem. Raises PinError."""

    def server(self) -> Server | None:
        """None, with one warning, when the active profile cannot save records in this system."""

    def session_space(self) -> str:
        """The space a session of the active profile starts from."""

    def notes(self) -> list[str]:
        """What in the active profile keeps its sessions out of a board's space."""

    def name_problem(self, space: str) -> str | None:
        """Why the system does not accept this name."""


class PinError(Exception):
    """The worker's session cannot be pointed at the board's space. The message is safe to log."""


def get(name: str) -> System | None:
    return import_module(f".{name}", __name__) if name in NAMES else None


def server(name: str) -> Server | None:
    """Where the active profile saves records in this system; None, with one warning, when it cannot."""
    system = get(name)
    if system is None:
        warn_once(f"unknown memory system {name!r}; its boards' cards are not saved")
        return None
    return system.server()


def provider() -> str:
    """The active profile's memory.provider, "" for none."""
    from hermes_cli.config import load_config

    return str((load_config().get("memory") or {}).get("provider") or "")
