"""OpenViking: a board's space is an account, chosen with OPENVIKING_ACCOUNT, and a card record is a file that a later one replaces."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from .. import host
from ..api import Api, ServerError
from ..banks import pin_env, warn_once

ACCOUNT_ENV = "OPENVIKING_ACCOUNT"

# The OpenViking plugin's own default.
LOCAL_URL = "http://127.0.0.1:1933"


@dataclass(frozen=True)
class OpenViking:
    """The active profile's OpenViking server."""

    api: Api
    user: str

    def save(self, account: str, item: dict) -> None:
        api = Api(self.api.url, {**self.api.headers, "X-OpenViking-Account": account, "X-OpenViking-User": self.user})
        # The server refuses to create a file without an extension.
        uri = f"viking://user/{self.user}/memories/kanban/{item['document_id']}.md"
        answer = api.request("/api/v1/content/write", {"uri": uri, "content": item["content"], "mode": "replace"})
        if answer.get("status") != "ok":
            raise ServerError("the server did not accept the record")

    def exists(self, account: str) -> None:
        """An unused account and an empty one give the same answers."""


@dataclass(frozen=True)
class Connection:
    """The active profile's settings, by the OpenViking plugin's own order."""

    url: str
    key: str = field(repr=False)
    account: str
    user: str
    headers: dict = field(repr=False)
    # Without an account beside it the key is a user's: the server takes the account from it and ignores the one asked for.
    user_key: bool


def connection() -> Connection:
    """The environment comes first, then config.yaml."""
    config = host.setting("memory.openviking")

    def identity(name: str) -> str:
        value = _env(f"OPENVIKING_{name.upper()}")
        return _text(config.get(name)) if value is None else value

    key, account = _env("OPENVIKING_API_KEY") or "", identity("account")
    return Connection(
        url=_url(_env("OPENVIKING_ENDPOINT") or _text(config.get("endpoint"))),
        key=key,
        account=account or "default",
        user=identity("user") or "default",
        headers=_extra_headers(_env("OPENVIKING_EXTRA_HEADERS")),
        user_key=bool(key) and not account,
    )


def _key_elsewhere() -> str | None:
    """Why the agent's connection is not in the profile's settings. This plugin does not read OpenViking's own key files."""
    config = host.setting("memory.openviking")
    if config.get("deployment") == "quick_local":
        return "deployment quick_local always uses the account and key of its own server"
    if config.get("use_ovcli_config"):
        return ("the profile takes its OpenViking key from an ovcli.conf, which this plugin does not read; set "
                "memory.openviking.use_ovcli_config to false, memory.openviking.endpoint, and OPENVIKING_API_KEY")
    return None


def server() -> OpenViking | None:
    if reason := _key_elsewhere():
        warn_once(f"{reason}; card records are not saved")
        return None
    found = connection()
    if found.user_key:
        warn_once("this profile's OpenViking API key belongs to one account; card records are not saved")
        return None
    return OpenViking(Api(found.url, {**found.headers, **({"X-API-Key": found.key} if found.key else {})}), found.user)


def pin(account: str) -> None:
    """OpenViking prefers this variable over config.yaml, but the profile's .env over both.

    So an account that is already set stays, and problem() finds it.
    """
    if _env(ACCOUNT_ENV) is None:
        pin_env(ACCOUNT_ENV, account)


def problem(account: str) -> str | None:
    """Why the variable would not choose the account of this profile's sessions."""
    if reason := _key_elsewhere():
        return reason
    if _env(ACCOUNT_ENV) not in (None, account):
        return (f"{ACCOUNT_ENV} is set for this profile and takes precedence over the board's bank; "
                "move it from .env to memory.openviking.account in config.yaml")
    if connection().user_key:
        return "the profile's OpenViking API key belongs to one account; choosing another needs a root key"
    return None


def session_space() -> str:
    return connection().account


def notes() -> list[str]:
    found = []
    if "openviking" in host.setting("mcp_servers"):
        found.append("the tools of mcp_servers.openviking keep using the account in that entry, not the board's space")
    return [*found, "turns queued while the OpenViking server is down are replayed into the space of the next session"]


def name_problem(account: str) -> str | None:
    if re.fullmatch(r"(?!_)[A-Za-z0-9_.@-]+", account) and account.count("@") < 2:
        return None
    return "an OpenViking account name holds only letters, digits, '_', '-', '.' and one '@', and does not start with '_'"


def _env(name: str) -> str | None:
    """An environment setting of the active profile. Unlike api.secret it tells an empty one from none."""
    value = host.secret(name)
    return None if value is None else value.strip()


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _url(value: str) -> str:
    url = value.rstrip("/") or LOCAL_URL
    if url in ("localhost", "127.0.0.1"):
        url += ":1933"
    return url if "://" in url else f"http://{url}"


def _extra_headers(value) -> dict:
    """Headers for a gateway in front of the server. They must not choose an account."""
    try:
        found = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return {}
    return {k: str(v) for k, v in found.items() if not k.lower().startswith("x-openviking-")} if isinstance(found, dict) else {}
