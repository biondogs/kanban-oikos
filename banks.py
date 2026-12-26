"""Board -> memory-bank mapping, shared by every profile on the machine.

Stored as JSON in <kanban home>/plugin-data/kanban-oikos/config.json:

    {
      "boards": {"ops": {"bank": "ops-memory", "mapped_at": 1766620800}},
      "default": {"bank": "default-memory", "mapped_at": 1766620800}
    }

"mapped_at" (epoch seconds) is when the board got this bank; `sync` ignores cards finished before it.
One invalid entry disables the whole mapping, with one warning, so malformed settings never pick a bank.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from pathlib import Path

from . import host

logger = logging.getLogger(__name__)

PLUGIN = "kanban-oikos"
CONFIG_FILENAME = "config.json"
# {variable: value} this plugin set in a worker, so a gateway or chat started by it can tell them from the operator's own.
PINNED_ENV = "KANBAN_OIKOS_PINNED"

_warned: set[str] = set()


class ConfigError(ValueError):
    """The mapping file exists but cannot be used."""


def warn_once(message: str) -> None:
    """Hooks re-read the mapping on every card; say each problem once per process."""
    if message not in _warned:
        _warned.add(message)
        logger.warning("kanban-oikos: %s", message)


def pin_env(name: str, value: str) -> None:
    """Set a variable for this worker, and note that it is ours."""
    pinned = {**json.loads(os.environ.get(PINNED_ENV) or "{}"), name: value}
    os.environ.update({name: value, PINNED_ENV: json.dumps(pinned)})


def drop_inherited_pins() -> None:
    """Forget what a worker that started this process had set."""
    for name, value in json.loads(os.environ.pop(PINNED_ENV, None) or "{}").items():
        if os.environ.get(name) == value:
            del os.environ[name]


def shared_dir() -> Path:
    return host.kanban_home() / "plugin-data" / PLUGIN


def _valid_settings(value) -> bool:
    return (isinstance(value, dict) and isinstance(value.get("bank"), str) and bool(value["bank"])
            and isinstance(value.get("system", ""), str))


def read_object(path: Path) -> dict:
    """A JSON object from another plugin's settings, {} when absent or unreadable."""
    try:
        found = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def read_config(data_dir: Path) -> dict | None:
    """The validated mapping, None when there is no file. Raises ConfigError when it is unusable."""
    path = Path(data_dir) / CONFIG_FILENAME
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError, RecursionError) as exc:
        raise ConfigError(f"cannot read {path} ({exc})") from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("boards"), dict):
        raise ConfigError(f"{path} has no 'boards' mapping")
    for board, entry in raw["boards"].items():
        if not _valid_settings(entry):
            raise ConfigError(f"{path}: settings of board {board!r} are invalid")
    if "default" in raw and not _valid_settings(raw["default"]):
        raise ConfigError(f"{path}: default settings are invalid")
    for entry in (*raw["boards"].values(), raw.get("default", {})):
        if entry.pop("additional_banks", None):
            warn_once(
                f"{path}: additional_banks is ignored; put recall banks in recall_additional_banks "
                "in the profile's hindsight/config.json"
            )
        if not isinstance(entry.get("mapped_at", 0), (int, float)):
            del entry["mapped_at"]  # unknown
    return raw


def load_config(data_dir: Path) -> dict | None:
    """The mapping in *data_dir*, or None when absent or invalid (invalid warns)."""
    try:
        return read_config(data_dir)
    except ConfigError as exc:
        warn_once(f"{exc}; no board bank is used")
        return None


def load_mapping() -> dict | None:
    return load_config(shared_dir())


def resolve_bank(config: dict | None, board: str) -> dict | None:
    """Resolve the memory-bank settings for a board (default for unknown boards)."""
    if not config:
        return None
    boards = config.get("boards") or {}
    if board in boards:
        return boards[board]
    default = config.get("default")
    return default if _valid_settings(default) else None


def write_json(path: Path, value: dict) -> Path:
    return write_text(path, json.dumps(value, indent=2))


def write_text(path: Path, text: str) -> Path:
    """Write atomically and readable by every profile; the files hold no secrets."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
    return path


def save_config(data_dir: Path, config: dict) -> Path:
    """Write the mapping; an entry without a mapping time counts as mapped now."""
    now = int(time.time())
    for entry in (*config["boards"].values(), *([config["default"]] if "default" in config else [])):
        entry.setdefault("mapped_at", now)
    return write_json(Path(data_dir) / CONFIG_FILENAME, config)
