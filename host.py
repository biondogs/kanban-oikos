"""What this plugin needs from Hermes and hermes_sdk does not offer.

No other module imports Hermes itself, so this file is the exact list of what a Hermes release can break. Each function
imports what it calls when it is called, which keeps the plugin quick to load.

The SDK has no access to kanban boards, to the settings of other profiles or of a memory provider, or to another
plugin's module.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from pathlib import Path
from types import ModuleType

# Boards


def kanban_home() -> Path:
    """The folder that every profile of the machine shares for its boards."""
    from hermes_cli.kanban_db import kanban_home

    return kanban_home()


def boards() -> list[str]:
    from hermes_cli.kanban_db import list_boards

    return [b["slug"] for b in list_boards(include_archived=False)]


def board_exists(board: str) -> bool:
    from hermes_cli.kanban_db import kanban_db_path

    return kanban_db_path(board=board).exists()


def open_board(board: str) -> AbstractContextManager:
    from hermes_cli.kanban_db_connect import connect_closing

    return connect_closing(board=board)


def tasks(conn) -> list:
    from hermes_cli.kanban_db import list_tasks

    return list_tasks(conn, include_archived=True)


def task(conn, task_id: str):
    from hermes_cli.kanban_db import get_task

    return get_task(conn, task_id)


def events(conn, task_id: str) -> list:
    from hermes_cli.kanban_db import list_events

    return list_events(conn, task_id)


def latest_run(conn, task_id: str):
    from hermes_cli.kanban_db import latest_run

    return latest_run(conn, task_id)


def redact(text: str) -> str:
    """Hermes' redaction for text that is kept. Unlike the SDK's it cannot be turned off, and it needs no services."""
    from hermes_cli.kanban_db import redact_review_value

    return redact_review_value(text)


# Profiles and their settings


def profile_home(name: str) -> str | None:
    """None when there is no profile of this name on the machine."""
    from hermes_cli.profiles import resolve_profile_env

    try:
        return resolve_profile_env(name)
    except (FileNotFoundError, ValueError):
        return None


def profile_scope(home: str) -> AbstractContextManager:
    """Within it, every function here answers for the profile at *home*."""
    from agent.runtime_scope import bind_profile_scope

    return bind_profile_scope(home)


def active_profile() -> str:
    from hermes_cli.profiles import get_active_profile_name

    return get_active_profile_name()


def home() -> Path:
    from hermes_constants import get_hermes_home

    return get_hermes_home()


def config() -> dict:
    """The profile's config.yaml with Hermes' defaults."""
    from hermes_cli.config import load_config

    return load_config()


def secret(name: str) -> str | None:
    """An environment setting of the profile, None when it has none."""
    from agent.secret_scope import UnscopedSecretError, get_secret

    try:
        return get_secret(name)
    except UnscopedSecretError:
        return None


def unscoped_secret_error() -> type[Exception]:
    """What a memory plugin raises when it reads a secret and Hermes has not said for which profile."""
    from agent.secret_scope import UnscopedSecretError

    return UnscopedSecretError


def env_file_settings() -> dict:
    """What the profile's own .env and secret sources set, without the environment of this process."""
    from agent.secret_scope import build_profile_secret_scope

    return build_profile_secret_scope(home())


def os_user() -> str:
    """The user id that Hermes gives a memory provider outside messaging platforms."""
    from gateway.session_worker_reservation import owner_worker_subject

    return owner_worker_subject()


def front_matter(text: str) -> dict:
    from agent.skill_utils import parse_frontmatter

    return parse_frontmatter(text)[0]


# Memory providers


def provider_module(name: str, module: str | None = None) -> ModuleType:
    """The module that Hermes itself uses for this memory plugin. Raises ImportError when it is not installed."""
    from plugins.memory import import_provider_module

    return import_provider_module(name, module) if module else import_provider_module(name)
