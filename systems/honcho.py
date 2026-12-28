"""Honcho: a board's space is a workspace, and a card record is a conclusion in a session named after the card.

Honcho's Hermes plugin reads one block of honcho.json. HERMES_HONCHO_HOST names it, so the operator adds a block for each board,
named like the board's bank.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from urllib.parse import quote

from .. import host
from ..api import Api, ServerError, secret
from ..banks import pin_env, read_object, warn_once

HOST_ENV = "HERMES_HONCHO_HOST"
NAME = re.compile(r"[a-zA-Z0-9_-]{1,512}")
CLOUD_URL = "https://api.honcho.dev"
# The mark of a block that the plugin reads as it stands; it rewrites any other from older settings.
SCHEMA = 2


@dataclass(frozen=True)
class Honcho:
    """The servers of the active profile: a board's block decides, and without one the profile's own."""

    blocks: dict = field(repr=False)
    own: str

    def save(self, workspace: str, item: dict) -> None:
        """Honcho cannot replace a conclusion, so add the new one, then delete those older than it."""
        api, peer = self._api(workspace), self._peer(workspace)
        base, session = f"/{quote(workspace, safe='')}", _as_name(item["document_id"])
        api.request("", {"id": workspace})
        api.request(f"{base}/peers", {"id": peer})
        api.request(f"{base}/sessions", {"id": session, "metadata": {"document_id": item["document_id"]}})

        def stored() -> list[dict]:
            return _list(api, f"{base}/conclusions", {"session_id": session})

        before = {c["id"] for c in stored()}
        problem = _send(api, f"{base}/conclusions", {"conclusions": [{
            "content": item["content"], "observer_id": peer, "observed_id": peer, "session_id": session}]})
        newest_first = stored()
        added = next((i for i, c in enumerate(newest_first)
                      if c["id"] not in before and c["content"] == item["content"]), None)
        if added is None:
            raise problem or ServerError("the server did not keep the record")
        # Another process may have saved the card since; its newer record stays.
        older = {c["id"] for c in newest_first[added + 1:]}
        for conclusion in older:
            _send(api, f"{base}/conclusions/{conclusion}", method="DELETE")
        if older and older & {c["id"] for c in stored()}:
            raise ServerError("an earlier record of the card was not deleted")

    def exists(self, workspace: str) -> bool | None:
        try:
            return bool(_list(self._api(workspace), "", {"id": workspace}))
        except ServerError as exc:
            if str(exc) == "HTTP 401":  # a key for one workspace may not list them
                return None
            raise

    def _block(self, workspace: str) -> dict:
        return self.blocks.get(workspace) or self.blocks.get(self.own) or {}

    def _api(self, workspace: str) -> Api:
        key, url = _connection(self._block(workspace))
        return Api(re.sub(r"/v\d+/*$", "", url).rstrip("/") + "/v3/workspaces", {"Authorization": f"Bearer {key}"} if key else {})

    def _peer(self, workspace: str) -> str:
        # Without a peerName Honcho knows this machine's user by uid.
        named = self._block(workspace).get("peerName")
        return _as_name(str(named or (f"uid:{os.getuid()}" if hasattr(os, "getuid") else self.own)).strip())


def _list(api: Api, path: str, filters: dict) -> list[dict]:
    items = api.request(f"{path}/list?size=100", {"filters": filters}).get("items")
    if not isinstance(items, list):
        raise ServerError("unexpected answer")
    return items


def _send(api: Api, path: str, payload: dict | None = None, method: str | None = None) -> ServerError | None:
    """Honcho answers these with a list or nothing, which Api refuses; the caller looks at what is stored instead."""
    try:
        api.request(path, payload, method)
    except ServerError as exc:
        return exc
    return None


def _connection(block: dict) -> tuple[str, str]:
    """(key, address). The key is always the profile's HONCHO_API_KEY; an apiKey in honcho.json is not used."""
    return (secret("HONCHO_API_KEY"),
            str(block.get("baseUrl") or "") or secret("HONCHO_BASE_URL") or secret("HONCHO_URL") or CLOUD_URL)


def _blocks() -> dict:
    """The blocks of the active profile's honcho.json."""
    hosts = read_object(host.home() / "honcho.json").get("hosts")
    return {name: block for name, block in hosts.items() if isinstance(block, dict)} if isinstance(hosts, dict) else {}


def _own() -> str:
    """The name of the profile's own block."""
    profile = host.active_profile()
    return "hermes" if profile == "default" else f"hermes_{re.sub(r'[^a-zA-Z0-9_-]', '_', profile).strip('_') or 'profile'}"


def server() -> Honcho | None:
    blocks, own = _blocks(), _own()
    key, url = _connection(blocks.get(own) or {})
    if (blocks.get(own) or {}).get("enabled") is False or (not key and url == CLOUD_URL):
        warn_once("this profile has Honcho turned off, or no HONCHO_API_KEY and no server address; card records are not saved")
        return None
    return Honcho(blocks, own)


def pin(workspace: str) -> None:
    """A name without a block would turn Honcho off for the session."""
    if problem(workspace) is None:
        pin_env(HOST_ENV, workspace)


def problem(workspace: str) -> str | None:
    block = _blocks().get(workspace)
    if block is None:
        return f"honcho.json has no block hosts.{workspace}; add one for this board"
    if block.get("schemaVersion") != SCHEMA:
        return f"the block hosts.{workspace} in honcho.json needs \"schemaVersion\": {SCHEMA}"
    if block.get("workspace") != workspace:
        return f"the block hosts.{workspace} in honcho.json needs \"workspace\": \"{workspace}\""
    if block.get("enabled") is False:
        return f"the block hosts.{workspace} in honcho.json is turned off"
    if _connection(block) == ("", CLOUD_URL):
        return f"the profile has no HONCHO_API_KEY, and the block hosts.{workspace} in honcho.json no baseUrl"
    return None


def name_problem(workspace: str) -> str | None:
    if not NAME.fullmatch(workspace):
        return "a Honcho workspace name has 1 to 512 letters, digits, - or _"
    if re.match(r"hermes(_|$)", workspace):
        return "names that begin with hermes are the profiles' own blocks in honcho.json"
    return None


def session_space() -> str:
    name = secret(HOST_ENV) or _own()
    return str((_blocks().get(name) or {}).get("workspace") or name)


def notes() -> list[str]:
    own = _own()
    unmarked = sorted(name for name, block in _blocks().items()
                      if not re.match(r"hermes(_|\.|$)", name) and name != own and not block.get("memoryFilesUploaded"))
    return [f"Honcho uploads this profile's MEMORY.md to the workspace of hosts.{name}; "
            "set \"memoryFilesUploaded\": \"no\" there to prevent it" for name in unmarked]


def _as_name(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "-", text)
