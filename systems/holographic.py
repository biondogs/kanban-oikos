"""Holographic: a space is an SQLite file that every profile of the machine shares, and a card record is a fact whose
only tag is the record's document_id."""

from __future__ import annotations

from dataclasses import dataclass
from functools import wraps
from pathlib import Path
from urllib.parse import quote

from ..api import ServerError
from ..banks import shared_dir, warn_once
from . import PinError

TITLE = "Holographic"
PLUGIN = "holographic"
# The class attribute with the file that this worker's provider opens.
PINNED = "kanban_oikos_db_path"

_pinned_space = ""


@dataclass(frozen=True)
class Holographic:
    """The store class of the active profile's plugin, and the vector size of that profile."""

    store: type
    hrr_dim: int  # another size than the agents' would make the store encode every fact again

    def save(self, space: str, item: dict) -> None:
        key, text = item["document_id"], item["content"]
        try:
            with self.store(db_path(space), hrr_dim=self.hrr_dim) as store, store._tx():
                rows = store.read("SELECT fact_id FROM facts WHERE tags = ?", (key,))
                if not rows:
                    _, saved = store.add_fact_status(text, category="project", tags=key)
                else:
                    saved = len(rows) == 1 and store.update_fact(rows[0]["fact_id"], content=text)
        except Exception as exc:  # SQLite's, the system's and the plugin's own; their text may quote the card or a path
            raise ServerError(type(exc).__name__) from None
        if not saved:
            raise ServerError("another fact has the record's text or its tag")

    def exists(self, space: str) -> bool | None:
        """The first record or session creates the file."""
        return db_path(space).is_file() or None


def server() -> Holographic | None:
    from plugins.memory import import_provider_module

    try:
        provider = import_provider_module(PLUGIN).HolographicMemoryProvider()
        return Holographic(import_provider_module(PLUGIN, "store").MemoryStore, provider._hrr_dim)
    except (ImportError, AttributeError):
        warn_once("this profile has no usable holographic plugin; card records are not saved")
        return None


def pin(space: str) -> None:
    """The plugin has no setting for one process, so its provider gets the file when it starts."""
    global _pinned_space
    from plugins.memory import import_provider_module

    if scope_note := _scope_note():
        raise PinError(scope_note)
    try:
        provider = import_provider_module(PLUGIN).HolographicMemoryProvider
        original = provider.initialize
        provider()._config  # noqa: B018 - raises when this version keeps its settings elsewhere
    except (ImportError, AttributeError):
        raise PinError("the holographic plugin is not installed or not a version this plugin knows") from None

    @wraps(original)
    def initialize(self, *args, **kwargs):
        self._config = {**self._config, "db_path": getattr(self, PINNED)}
        return original(self, *args, **kwargs)

    if not hasattr(provider, PINNED):
        provider.initialize = initialize
    setattr(provider, PINNED, str(db_path(space)))
    _pinned_space = space


def db_path(space: str) -> Path:
    return shared_dir() / "holographic" / quote(space, safe="") / "memory_store.db"


def name_problem(space: str) -> str | None:
    folder = quote(space, safe="")
    if folder in (".", "..") or len(folder) > 255:
        return "the name must work as a folder name: not . or .., and at most 255 bytes when URL-encoded"
    return None


def profile_config() -> dict:
    """The plugin's section in the active profile's config.yaml."""
    from hermes_cli.config import cfg_get, load_config_readonly

    config = cfg_get(load_config_readonly(), "plugins", "hermes-memory-store", default=None)
    return config if isinstance(config, dict) else {}


def session_space() -> str:
    """The board's space in a worker, else the profile's file."""
    return _pinned_space or str(profile_config().get("db_path", "$HERMES_HOME/memory_store.db"))


def _scope_note() -> str | None:
    """With any other scope the plugin opens a file per user or chat beside db_path, or none in a worker."""
    scope = str(profile_config().get("scope") or "").strip().lower()
    return None if scope in ("", "profile") else "a scope other than profile keeps the agent out of the board's file"


def notes() -> list[str]:
    return [note] if (note := _scope_note()) else []
