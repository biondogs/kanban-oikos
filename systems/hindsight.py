"""Hindsight: a board's bank is chosen with HINDSIGHT_BANK_ID, and a card record is a document that a later one replaces."""

from __future__ import annotations

import json
from dataclasses import dataclass
from urllib.parse import quote, urlencode

from .. import host
from ..api import Api, ServerError, secret
from ..banks import pin_env, warn_once

BANK_ENV = "HINDSIGHT_BANK_ID"

# The Hindsight plugin's own defaults.
CLOUD_URL = "https://api.hindsight.vectorize.io"
LOCAL_URL = "http://localhost:8888"


@dataclass(frozen=True)
class Hindsight:
    """The active profile's Hindsight server."""

    api: Api

    def save(self, bank: str, item: dict) -> None:
        answer = self.api.request(f"/{quote(bank, safe='')}/memories", {"items": [item], "async": True})
        if answer.get("success") is not True:
            raise ServerError("the server did not accept the record")

    def exists(self, bank: str) -> bool:
        found = self.api.request("?" + urlencode({"q": bank, "limit": 1000})).get("banks") or []
        return any(bank == b.get("bank_id") or bank in (b.get("matched_aliases") or []) for b in found)


def server() -> Hindsight | None:
    config = profile_config()
    mode = (config.get("mode") if config else secret("HINDSIGHT_MODE")) or "cloud"
    if mode in ("local", "local_embedded"):
        warn_once("Hindsight mode local_embedded is not supported for card records; none are saved")
        return None
    key = config.get("api_key") or config.get("apiKey") or secret("HINDSIGHT_API_KEY")
    if mode == "cloud" and not key:
        warn_once("this profile has no Hindsight API key; card records are not saved")
        return None
    url = config.get("api_url") or secret("HINDSIGHT_API_URL") or (CLOUD_URL if mode == "cloud" else LOCAL_URL)
    return Hindsight(Api(url.rstrip("/") + "/v1/default/banks", {"Authorization": f"Bearer {key}"} if key else {}))


def pin(bank: str) -> None:
    """Hindsight prefers this variable over the bank in its config file."""
    pin_env(BANK_ENV, bank)


def problem(bank: str) -> str | None:
    return None


def name_problem(bank: str) -> str | None:
    return None


def profile_config() -> dict:
    """The active profile's hindsight/config.json, {} when absent or unreadable."""
    try:
        config = json.loads((host.home() / "hindsight" / "config.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return config if isinstance(config, dict) else {}


def session_space() -> str:
    """By Hindsight's own order."""
    return secret(BANK_ENV) or profile_config().get("bank_id") or "hermes"


def notes() -> list[str]:
    config, found = profile_config(), []
    if config.get("bank_id_template"):
        found.append("bank_id_template")
    chats = config.get("chats")
    if isinstance(chats, dict) and any(isinstance(c, dict) and c.get("bank_id") for c in chats.values()):
        found.append("bank_id in a chats entry")
    if config.get("trusted_project_dirs"):
        found.append("a .hindsight/config.toml under trusted_project_dirs")
    return [f"{setting} takes precedence over the board's bank" for setting in found]
