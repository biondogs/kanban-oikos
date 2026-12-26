"""supermemory: a board's space is a namespace, chosen with SUPERMEMORY_NAMESPACE, and a card record is a document with its own id."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from urllib.parse import quote

from ..api import Api, ServerError, secret
from ..banks import pin_env, warn_once

TITLE = "supermemory"
NAMESPACE_ENV = "SUPERMEMORY_NAMESPACE"
# The variable's name in the plugin's 1.x releases, which it still reads.
OLD_NAMESPACE_ENV = "SUPERMEMORY_CONTAINER_TAG"

# The supermemory plugin's own defaults.
CLOUD_URL = "https://api.supermemory.ai"
NAMESPACE = "hermes"


@dataclass(frozen=True)
class Supermemory:
    """The active profile's supermemory server, hosted or self-hosted."""

    api: Api

    def save(self, space: str, item: dict) -> None:
        """PATCH replaces a document's text; a second POST with the same id would append to it."""
        documents, doc_id = f"{_path(space)}/document", item["document_id"]
        # superrag keeps the text searchable as it is; the default would also have a model extract facts from it.
        record = {"content": item["content"], "metadata": {"tags": item["tags"]}, "taskType": "superrag"}
        try:
            answer = self.api.request(f"{documents}/{quote(doc_id, safe='')}", record, "PATCH")
        except ServerError as exc:
            if not _not_found(exc):
                raise
            answer = self.api.request(documents, {"id": doc_id, **record})
        if answer.get("id") != doc_id:
            raise ServerError("the server did not accept the record")

    def exists(self, space: str) -> bool:
        try:
            self.api.request(_path(space))
        except ServerError as exc:
            if _not_found(exc):
                return False
            raise
        return True


def _path(space: str) -> str:
    return f"/ns/{quote(space, safe='')}"


def _not_found(exc: ServerError) -> bool:
    return str(exc) == "HTTP 404"


def server() -> Supermemory | None:
    key = secret("SUPERMEMORY_API_KEY")
    if not key:
        warn_once("this profile has no supermemory API key; card records are not saved")
        return None
    url = str(profile_config().get("base_url") or "").strip() or secret("SUPERMEMORY_BASE_URL").strip() or CLOUD_URL
    return Supermemory(Api(url.rstrip("/"), {"Authorization": f"Bearer {key}"}))


def pin(space: str) -> None:
    """The plugin prefers this variable over its config files."""
    pin_env(NAMESPACE_ENV, space)


def name_problem(space: str) -> str | None:
    """The plugin would rewrite any other name, and two banks could become one."""
    if re.fullmatch(r"[a-zA-Z0-9_:-]{1,100}", space):
        return None
    return "a supermemory namespace has 1 to 100 characters: ASCII letters, digits, '_', '-' and ':'"


def profile_config() -> dict:
    """The active profile's supermemory.json, then the config panel's file on top, as the plugin merges them."""
    from hermes_constants import get_hermes_home

    config = {}
    for name in ("supermemory.json", "supermemory/config.json"):
        try:
            found = json.loads((get_hermes_home() / name).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if isinstance(found, dict):
            # container_tag is the 1.x name of namespace.
            found = {"namespace": found.get("container_tag"), **found}
            config.update({key: value for key, value in found.items() if value is not None})
    return config


def session_space() -> str:
    """By the plugin's own order. The plugin respells characters that a namespace cannot have."""
    from hermes_cli.profiles import get_active_profile_name

    configured = str(profile_config().get("namespace") or "")
    names = (secret(NAMESPACE_ENV), secret(OLD_NAMESPACE_ENV), configured)
    return next((name.strip() for name in names if name.strip()), NAMESPACE).replace("{identity}", get_active_profile_name())


def notes() -> list[str]:
    scope = str(profile_config().get("memory_scope") or "").strip().lower()
    if scope not in ("user", "chat"):
        return []
    return [f"memory_scope {scope} splits the board's namespace by {scope}, so the agent may not see the board's records; use shared"]
