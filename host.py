"""Everything this plugin asks Hermes for, by two public ways: the SDK's services, and `hermes` commands that print JSON.

The SDK has no access to kanban boards or to config.yaml. Hermes' own commands do, for any board and any profile.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from hermes_sdk import Services

TIMEOUT = 30.0
# All that a `hermes` command gets from this process, whose environment holds the .env of one profile. The command loads the
# settings of its own profile.
PASSED_ON = (
    # The machine
    "PATH", "HOME", "TZ", "LANG", "LC_ALL", "LC_CTYPE", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "SYSTEMROOT", "COMSPEC", "PATHEXT", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
    # The last one tells Hermes that the others are a profile's own folder, which it then replaces with the command's
    "TMPDIR", "TEMP", "TMP", "HERMES_SCRATCH_DIR",
    # Where Hermes and its boards are, and what the administrator decided
    "HERMES_HOME", "HERMES_REAL_HOME", "HERMES_RUNTIME_DIR", "HERMES_INSTALL_STATE_DIR", "HERMES_CONTAINER", "HERMES_KANBAN_HOME",
    "HERMES_MANAGED", "HERMES_MANAGED_DIR", "HERMES_DISABLE_LAZY_INSTALLS",
    "HERMES_CONFIG_BACKEND", "HERMES_CONFIG_REMOTE_URL", "HERMES_CONFIG_INSTANCE_ID",
    # What keeps a worker, and all that it starts, to its own board
    "HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD", "HERMES_KANBAN_TASK", "HERMES_DELEGATED_CHILD_CONTEXT",
)

# One gateway process can serve several profiles, so each call brings the services of its own.
_serving: ContextVar[Services | None] = ContextVar("kanban_oikos_services", default=None)
_started: Services | None = None


class HermesError(Exception):
    """A `hermes` command failed. The message is safe to log: it holds no card text or setting."""


def start(services: Services) -> None:
    """What to use outside a call that brings its own."""
    global _started
    _started = services


@contextmanager
def serving(services: Services) -> Iterator[None]:
    token = _serving.set(services)
    try:
        yield
    finally:
        _serving.reset(token)


def _services() -> Services:
    found = _serving.get() or _started
    if found is None:
        raise RuntimeError("the plugin was not started by Hermes")
    return found


# The profile


def home() -> Path:
    return _services().profile_home


def active_profile() -> str:
    return _services().profile


def profiles() -> tuple[str, ...]:
    return _services().profiles.names


def secret(name: str) -> str | None:
    """A setting from the profile's environment. Only names that plugin.yaml lists are available."""
    return _services().secrets.get(name)


def redact(text: str) -> str:
    return _services().redaction.redact(text)


# Commands


def hermes(*args: str, profile: str | None = None) -> Any:
    """What a `hermes` command prints as a JSON object or list."""
    program = shutil.which("hermes")
    if program is None:
        raise HermesError("the hermes command is not on the PATH")
    env = {name: os.environ[name] for name in PASSED_ON if name in os.environ}
    try:
        done = subprocess.run([program, "-p", profile or active_profile(), *args], env=env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=TIMEOUT, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HermesError(f"hermes {args[0]}: {type(exc).__name__}") from None
    if done.returncode:
        raise HermesError(f"hermes {args[0]} exited with {done.returncode}")
    # Another plugin may print a line of its own before the answer.
    for start in re.finditer(r"^[\[{]", done.stdout, re.MULTILINE):
        try:
            return json.JSONDecoder().raw_decode(done.stdout, start.start())[0]
        except ValueError:
            continue
    raise HermesError(f"hermes {args[0]} printed no JSON")


def setting(key: str) -> dict:
    """A section of the profile's config.yaml, {} when it is not set or cannot be read."""
    try:
        found = hermes("config", "get", key, "--json")
    except HermesError:
        return {}
    return found if isinstance(found, dict) else {}


# Boards


def kanban_home() -> Path:
    """The folder that every profile of the machine shares for its boards."""
    if override := os.environ.get("HERMES_KANBAN_HOME", "").strip():
        return Path(override).expanduser()
    profile = home()
    return profile.parent.parent if profile.parent.name == "profiles" else profile


def boards() -> list[str]:
    return [b["slug"] for b in hermes("kanban", "boards", "list", "--json")]


def cards(board: str) -> list[dict]:
    """Every card of the board, archived ones included, without events and runs."""
    return hermes("kanban", "--board", board, "list", "--archived", "--json")


def card(board: str, card_id: str) -> dict:
    """{"task": ..., "events": [...], "runs": [...]}, oldest first."""
    return hermes("kanban", "--board", board, "show", card_id, "--json")
