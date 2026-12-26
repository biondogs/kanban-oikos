"""Holographic has no server: its real plugin runs, and this reads the SQLite files that it leaves."""

import json
import os
import sqlite3
import subprocess
from pathlib import Path
from urllib.parse import quote, unquote

PROVIDER = "holographic"
FACT = "The orchard behind the workshop grows pears."
# The model sees fact_store directly: Hermes does not defer the tools of a memory provider.
CARD_CALLS = [
    "CALL fact_store " + json.dumps({"action": "add", "content": FACT}),
    "CALL fact_store " + json.dumps({"action": "search", "query": "orchard pears"}),
]
INSTALL = ""
FILE = "memory_store.db"


class Stub:
    url = ""

    def __init__(self, port, root: Path):
        self.root = Path(root)
        self._seen = {}  # (file, fact) -> (text, times recalled)
        self._traffic = []

    def _files(self):
        """The boards' files, and those of the default profile and the named ones: FILE itself or a folder with it."""
        hermes = self.root.parents[1]
        for folder in (self.root / "holographic", hermes, hermes / "profiles"):
            yield from folder.glob(f"*/{FILE}")
        yield from hermes.glob(FILE)
        yield from hermes.glob(f"profiles/*/*/{FILE}")

    def traffic(self) -> list[tuple[str, str]]:
        """What changed in the files since the last call is added at the end. A fact that is added again and a search
        that finds nothing leave no trace. The plugin writes its recall counts when the session ends."""
        for path in sorted(set(self._files())):
            space = unquote(path.parent.name)
            for fact, text, tags, recalled in _rows(path, "SELECT fact_id, content, tags, retrieval_count FROM facts"):
                old_text, old_recalled = self._seen.get((path, fact), (None, 0))
                if text != old_text:
                    old_recalled = 0  # the plugin counts anew for another text
                    if not tags.startswith("kanban:"):
                        self._traffic.append(("write", space))
                if recalled > old_recalled:
                    self._traffic.append(("read", space))
                self._seen[path, fact] = text, recalled
        return list(self._traffic)

    def records(self, space) -> dict[str, str]:
        path = self.root / "holographic" / quote(space, safe="") / FILE
        return dict(_rows(path, "SELECT tags, content FROM facts WHERE tags LIKE 'kanban:%' ORDER BY fact_id"))


def _rows(path, query):
    if not path.exists():
        return []
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=10)
    try:
        return conn.execute(query).fetchall()
    finally:
        conn.close()


def configure(home: Path, url: str, own: str) -> None:
    """The wizard writes every field it asks for, with its default, into config.yaml; the file is this profile's own."""
    settings = {"db_path": f"$HERMES_HOME/{quote(own, safe='')}/{FILE}", "auto_extract": "false", "default_trust": "0.5",
                "hrr_dim": "1024"}
    for name, value in (("memory.provider", PROVIDER), *((f"plugins.hermes-memory-store.{k}", v) for k, v in settings.items())):
        subprocess.run(["hermes", "config", "set", name, value], env={**os.environ, "HERMES_HOME": str(home)}, check=True,
                       capture_output=True, timeout=120)
