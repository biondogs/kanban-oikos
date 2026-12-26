"""HTTP requests to a memory server, with one time limit and errors that are safe to log."""

from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

TIMEOUT = 5.0


class ServerError(Exception):
    """A request failed. The message is safe to log: it holds no key, URL, record or server text."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the key to wherever the answer points."""

    def redirect_request(self, *args, **kwargs):
        return None


@dataclass(frozen=True)
class Api:
    """A server's address, and the headers that carry the key."""

    url: str
    headers: dict = field(default_factory=dict, repr=False)

    def request(self, path: str, payload: dict | None = None, method: str | None = None) -> dict:
        if not self.url.startswith(("http://", "https://")):
            raise ServerError("the server's address is not an http address")
        headers = {"Content-Type": "application/json", "User-Agent": "kanban-oikos", **self.headers}
        data = None if payload is None else json.dumps(payload).encode()
        deadline = time.monotonic() + TIMEOUT
        try:
            request = urllib.request.Request(self.url + path, data=data, headers=headers, method=method)
            with urllib.request.build_opener(_NoRedirect).open(request, timeout=TIMEOUT) as response:
                answer = json.loads(_read(response, deadline))
        except urllib.error.HTTPError as exc:
            exc.close()
            raise ServerError(f"HTTP {exc.code}") from None
        except (OSError, ValueError, http.client.HTTPException) as exc:
            raise ServerError(type(getattr(exc, "reason", exc)).__name__) from None
        if not isinstance(answer, dict):
            raise ServerError("unexpected answer")
        return answer


def _read(response, deadline: float) -> bytes:
    """The whole answer; the socket timeout alone restarts with every byte the server sends."""
    body = b""
    while chunk := response.read1():
        body += chunk
        if time.monotonic() > deadline:
            raise TimeoutError
    return body


def secret(name: str) -> str:
    """An environment setting of the active profile, "" when it has none."""
    from agent.secret_scope import UnscopedSecretError, get_secret

    try:
        return get_secret(name) or ""
    except UnscopedSecretError:
        return ""
