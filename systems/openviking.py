"""OpenViking: a board's space is an account, chosen with OPENVIKING_ACCOUNT, and a card record is a file that a later one replaces."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..api import Api, ServerError
from ..banks import pin_env, warn_once
from . import PinError

TITLE = "OpenViking"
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
    quick_local: bool
    # The server takes the account from such a key and ignores the one that is asked for.
    user_key: bool


def connection() -> Connection:
    """The environment comes first, then the linked ovcli.conf, then config.yaml."""
    from hermes_cli.config import load_config

    config = (load_config().get("memory") or {}).get("openviking")
    config = config if isinstance(config, dict) else {}
    quick_local = config.get("deployment") == "quick_local"
    linked = _ovcli_conf(config, quick_local)

    def env(name: str) -> str | None:
        return None if quick_local else _env(f"OPENVIKING_{name}")

    root_key = _text(linked.get("root_api_key"))
    linked_key = _text(linked.get("api_key")) or root_key
    key = env("API_KEY")
    if key is None:  # an empty one is final
        key = linked_key

    def identity(name: str) -> str:
        value = env(name.upper())
        if value is None:
            named = _text(linked.get(name) or linked.get(f"{name}_id")) if linked_key in ("", root_key) else ""
            value = named or _text(config.get(name))
        return value

    account = identity("account")
    return Connection(
        url=_url(env("ENDPOINT") or _text(linked.get("url")) or _text(config.get("endpoint"))),
        key=key,
        account=account or "default",
        user=identity("user") or "default",
        headers=_extra_headers(env("EXTRA_HEADERS")) or _extra_headers(linked.get("extra_headers")),
        quick_local=quick_local,
        user_key=bool(key) and key != root_key and (key == linked_key or not account),
    )


def server() -> OpenViking | None:
    found = connection()
    if found.user_key:
        warn_once("this profile's OpenViking API key belongs to one account; card records are not saved")
        return None
    return OpenViking(Api(found.url, {**found.headers, **({"X-API-Key": found.key} if found.key else {})}), found.user)


def pin(account: str) -> None:
    """OpenViking prefers this variable over a linked ovcli.conf and config.yaml, but not over the profile's .env."""
    if reasons := _fixed_account():
        raise PinError(reasons[0])
    pin_env(ACCOUNT_ENV, account)


def session_space() -> str:
    return connection().account


def notes() -> list[str]:
    from hermes_cli.config import load_config

    found = _fixed_account()
    if "openviking" in (load_config().get("mcp_servers") or {}):
        found.append("the tools of mcp_servers.openviking keep using the account in that entry, not the board's space")
    return [*found, "turns queued while the OpenViking server is down are replayed into the space of the next session"]


def name_problem(account: str) -> str | None:
    if re.fullmatch(r"(?!_)[A-Za-z0-9_.@-]+", account) and account.count("@") < 2:
        return None
    return "an OpenViking account name holds only letters, digits, '_', '-', '.' and one '@', and does not start with '_'"


def _fixed_account() -> list[str]:
    """Why OPENVIKING_ACCOUNT in the process would not choose the account of this profile's sessions."""
    from agent.secret_scope import build_profile_secret_scope
    from hermes_constants import get_hermes_home

    settings, reasons = connection(), []
    if settings.quick_local:
        reasons.append("deployment quick_local always uses the account of its own server")
    # What the plugin itself reads before the process environment.
    elif ACCOUNT_ENV in build_profile_secret_scope(get_hermes_home()):
        reasons.append(f"{ACCOUNT_ENV} in the profile's .env takes precedence over the board's space; "
                       "move it to memory.openviking.account in config.yaml")
    if settings.user_key:
        reasons.append("the profile's OpenViking API key belongs to one account; choosing another needs a root key")
    return reasons


def _ovcli_conf(config: dict, quick_local: bool) -> dict:
    """The ovcli.conf this profile is linked to, {} when there is none or it is unreadable."""
    from hermes_constants import get_hermes_home

    if quick_local:
        path = get_hermes_home() / "openviking" / "ovcli.conf"
    elif config.get("use_ovcli_config"):
        path = Path(_env("OPENVIKING_CLI_CONFIG_FILE") or config.get("ovcli_config_path") or "~/.openviking/ovcli.conf")
    else:
        return {}
    try:
        found = json.loads(path.expanduser().read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _env(name: str) -> str | None:
    """An environment setting of the active profile. Unlike api.secret it tells an empty one from none."""
    from agent.secret_scope import UnscopedSecretError, get_secret

    try:
        value = get_secret(name)
    except UnscopedSecretError:
        return None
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
