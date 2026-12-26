"""mem0: a board's space is a mem0 user id, and a card record is a memory found again by its run id."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from urllib.parse import quote, urlencode

from ..api import Api, ServerError, secret
from ..banks import PINNED_ENV, pin_env, warn_once
from . import PinError

TITLE = "mem0"
USER_ENV = "MEM0_USER_ID"
# The mem0 plugin takes this user id for "none configured", wherever it comes from.
PLACEHOLDER = "hermes-user"


@dataclass(frozen=True)
class Mem0:
    """The active profile's self-hosted mem0 server."""

    api: Api

    def save(self, user: str, item: dict) -> None:
        """mem0 has no upsert: look the record up, then change it or add it."""
        document = item["document_id"]
        metadata = {"document_id": document, "tags": item["tags"]}
        found = self._memories({"user_id": user, "run_id": document})
        if not found:
            added = self.api.request("/memories", {
                "messages": [{"role": "user", "content": item["content"]}], "infer": False,
                "user_id": user, "run_id": document, "agent_id": "kanban-oikos", "metadata": metadata,
            })
            if not _results(added):
                raise ServerError("the server did not accept the record")
            return
        first, *copies = (f"/memories/{quote(memory['id'], safe='')}" for memory in found)
        self.api.request(first, {"text": item["content"], "metadata": metadata}, "PUT")
        # Two processes that save one card at once can both add it.
        for copy in copies:
            self.api.request(copy, method="DELETE")

    def exists(self, user: str) -> bool | None:
        """mem0 knows a user only by the memories it has."""
        return True if self._memories({"user_id": user, "top_k": 1}) else None

    def _memories(self, query: dict) -> list[dict]:
        return _results(self.api.request("/memories?" + urlencode(query)))


def _results(answer: dict) -> list[dict]:
    results = answer.get("results")
    if not isinstance(results, list) or not all(isinstance(m, dict) and isinstance(m.get("id"), str) for m in results):
        raise ServerError("unexpected answer")
    return results


def server() -> Mem0 | None:
    config = profile_config()
    if config["mode"] == "oss":
        warn_once("mem0 mode oss has no server to send card records to; none are saved")
        return None
    if not config["host"]:
        warn_once("this profile has no self-hosted mem0 server, and Mem0 Cloud is not supported; card records are not saved")
        return None
    key = config["api_key"]
    return Mem0(Api(config["host"].rstrip("/"), {"X-API-Key": key} if key else {}))


def pin(user: str) -> None:
    """A user id in mem0.json, where the setup wizard always writes one, beats the variable; so replace it as it is read."""
    from plugins.memory import import_provider_module

    try:
        module = import_provider_module("mem0")
        load = module._load_config
    except (ImportError, AttributeError) as exc:
        raise PinError(f"the mem0 plugin cannot be pointed at it ({type(exc).__name__})") from None
    module._load_config = lambda: {**load(), "user_id": user}
    pin_env(USER_ENV, user)


def name_problem(user: str) -> str | None:
    if any(c.isspace() for c in user):
        return "a mem0 user id cannot contain whitespace"
    if user == PLACEHOLDER:
        return f"the mem0 plugin ignores the user id {PLACEHOLDER}"
    if user == "*":
        return "mem0 reads the user id * as every user"
    return None


def profile_config() -> dict:
    """The active profile's settings by the mem0 plugin's own order: mem0.json, then the environment."""
    from hermes_constants import get_hermes_home
    from utils import read_json_or_empty

    env = {"mode": secret("MEM0_MODE") or "platform", "host": secret("MEM0_HOST"),
           "api_key": secret("MEM0_API_KEY"), "user_id": secret(USER_ENV)}
    return {**env, **{k: v for k, v in read_json_or_empty(get_hermes_home() / "mem0.json").items() if v not in (None, "")}}


def session_space() -> str:
    """The space pin() chose, else the profile's own, else the operating-system user that Hermes passes to the plugin."""
    from gateway.session_worker_reservation import owner_worker_subject

    if pinned := json.loads(os.environ.get(PINNED_ENV) or "{}").get(USER_ENV):
        return pinned
    own = profile_config()["user_id"]
    return own if own and own != PLACEHOLDER else owner_worker_subject()


def notes() -> list[str]:
    config = profile_config()
    store = (config.get("oss") or {}).get("vector_store") or {}
    settings = store.get("config") or {}
    if (config["mode"] == "oss" and store.get("provider", "qdrant") == "qdrant"
            and not any(settings.get(k) for k in ("host", "url", "api_key"))):
        return ["mem0's local storage serves one process at a time, so a second worker or a chat goes without memory"]
    return []
