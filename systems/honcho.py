"""Honcho: a board's space is a workspace, and a card record is a conclusion in a session named after the card."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from urllib.parse import quote

from ..api import Api, ServerError
from ..banks import warn_once
from . import PinError

TITLE = "Honcho"
NAME = re.compile(r"[a-zA-Z0-9_-]{1,512}")

# The Honcho SDK's own addresses, by HONCHO_ENVIRONMENT.
URLS = {"production": "https://api.honcho.dev", "local": "http://localhost:8000"}


@dataclass(frozen=True)
class Honcho:
    """The active profile's Honcho server, and the peer that stands for its user."""

    api: Api
    peer: str

    def save(self, workspace: str, item: dict) -> None:
        """Honcho cannot replace a conclusion, so add the new one, then delete those older than it."""
        base, session = f"/{quote(workspace, safe='')}", _as_name(item["document_id"])
        self.api.request("", {"id": workspace})
        self.api.request(f"{base}/peers", {"id": self.peer})
        self.api.request(f"{base}/sessions", {"id": session, "metadata": {"document_id": item["document_id"]}})

        def stored() -> list[dict]:
            return self._list(f"{base}/conclusions", {"session_id": session})

        before = {c["id"] for c in stored()}
        problem = self._send(f"{base}/conclusions", {"conclusions": [{
            "content": item["content"], "observer_id": self.peer, "observed_id": self.peer, "session_id": session}]})
        newest_first = stored()
        added = next((i for i, c in enumerate(newest_first)
                      if c["id"] not in before and c["content"] == item["content"]), None)
        if added is None:
            raise problem or ServerError("the server did not keep the record")
        # Another process may have saved the card since; its newer record stays.
        older = {c["id"] for c in newest_first[added + 1:]}
        for conclusion in older:
            self._send(f"{base}/conclusions/{conclusion}", method="DELETE")
        if older and older & {c["id"] for c in stored()}:
            raise ServerError("an earlier record of the card was not deleted")

    def exists(self, workspace: str) -> bool | None:
        try:
            return bool(self._list("", {"id": workspace}))
        except ServerError as exc:
            if str(exc) == "HTTP 401":  # a key for one workspace may not list them
                return None
            raise

    def _list(self, path: str, filters: dict) -> list[dict]:
        items = self.api.request(f"{path}/list?size=100", {"filters": filters}).get("items")
        if not isinstance(items, list):
            raise ServerError("unexpected answer")
        return items

    def _send(self, path: str, payload: dict | None = None, method: str | None = None) -> ServerError | None:
        """Honcho answers these with a list or nothing, which Api refuses; the caller looks at what is stored instead."""
        try:
            self.api.request(path, payload, method)
        except ServerError as exc:
            return exc
        return None


def server() -> Honcho | None:
    from hermes_cli.config import load_config
    from plugins.memory import import_provider_module

    config = profile_config()
    url = _usable(config) and (
        config.base_url or (load_config().get("honcho") or {}).get("base_url") or URLS.get(config.environment))
    if not url:
        warn_once("this profile has no usable Honcho settings; card records are not saved")
        return None
    # The access token of a signed-in profile lasts an hour; None for any other key.
    token, _ = import_provider_module("honcho", "oauth").ensure_fresh_token(config.bound_config_path(), config.host)
    key = token or config.api_key
    # Without a peerName Honcho knows this machine's user by uid.
    peer = config.peer_name or (f"uid:{os.getuid()}" if hasattr(os, "getuid") else config.ai_peer)
    return Honcho(Api(re.sub(r"/v\d+/*$", "", url).rstrip("/") + "/v3/workspaces",
                      {"Authorization": f"Bearer {key}"} if key else {}), _as_name(peer.strip()))


def pin(workspace: str) -> None:
    """No setting of Honcho's beats all others, so its config class is made to answer with this workspace."""
    from plugins.memory import import_provider_module

    try:
        cls = import_provider_module("honcho", "client").HonchoClientConfig
        originals = {name: getattr(cls, name).__func__ for name in ("from_global_config", "from_env")}
        missing = {"workspace_id", "host", "raw"} - cls.__dataclass_fields__.keys()
    except ImportError:
        raise PinError("the honcho plugin cannot be loaded") from None
    except AttributeError:
        missing = {"HonchoClientConfig"}
    if missing:
        raise PinError("this version of the honcho plugin keeps its settings in another way")

    def pinned(original):
        def resolve(klass, *args, **kwargs):
            config = original(klass, *args, **kwargs)
            config.workspace_id = workspace
            # Honcho uploads the profile's MEMORY.md once, to the first workspace it opens; that must not be a board's.
            block = config.raw.setdefault("hosts", {}).setdefault(config.host, {})
            block.setdefault("memoryFilesUploaded", "board")
            return config

        return classmethod(resolve)

    for name, original in originals.items():
        setattr(cls, name, pinned(original))


def name_problem(workspace: str) -> str | None:
    return None if NAME.fullmatch(workspace) else "a Honcho workspace name has 1 to 512 letters, digits, - or _"


def profile_config():
    """What the honcho plugin itself reads for the active profile (HonchoClientConfig), None when it cannot be asked."""
    from agent.secret_scope import UnscopedSecretError
    from plugins.memory import import_provider_module

    try:
        return import_provider_module("honcho", "client").HonchoClientConfig.from_global_config()
    except (ImportError, UnscopedSecretError):
        return None


def session_space() -> str:
    config = profile_config()
    return config.workspace_id if config else ""


def notes() -> list[str]:
    config = profile_config()
    if config is None or _usable(config):
        return []
    return ["Honcho is turned off, or has neither a key nor a server address, so sessions have no memory"]


def _usable(config) -> bool:
    """By Honcho's own rule."""
    return bool(config and config.enabled and (config.api_key or config.base_url))


def _as_name(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "-", text)
