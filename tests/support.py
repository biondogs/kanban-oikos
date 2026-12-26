"""Shared fixtures. These tests run the plugin against real Hermes modules and real board databases."""

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent

_spec = importlib.util.spec_from_file_location(
    "kanban_oikos", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
)
plugin = importlib.util.module_from_spec(_spec)
sys.modules["kanban_oikos"] = plugin
_spec.loader.exec_module(plugin)

sys.path.insert(0, str(ROOT / "test" / "e2e"))

from kanban_oikos import api, banks, records, systems  # noqa: F401
from kanban_oikos.systems import hindsight  # noqa: F401
from stub_server import StubServer  # noqa: F401

LOGGER = "kanban_oikos"


class StubCtx:
    def __init__(self):
        self.hooks = {}
        self.tools = {}
        self.offered_when = {}
        self.sections = {}
        self.skills = {}

    def register_hook(self, name, cb):
        self.hooks[name] = cb

    def register_tool(self, name, toolset, schema, handler, check_fn=None):
        self.tools[name] = handler
        self.offered_when[name] = check_fn

    def register_system_prompt_section(self, id, content, *, position="after_memory", max_chars=4_000):
        if len(content) > 4_000:
            raise ValueError("over the limit of Hermes 1.0.7")
        self.sections[id] = content

    def register_skill(self, name, path, description="", frontmatter=None):
        self.skills[name] = (path, description, frontmatter)

    def register_cli_command(self, name, help, setup, handler):
        self.cli = (name, setup, handler)


class HermesCase(unittest.TestCase):
    """A throwaway Hermes root with no Hermes or Hindsight variable inherited from the caller."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "hermes"
        self.root.mkdir()
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("HERMES_", "HINDSIGHT_", "KANBAN_OIKOS_"))}
        env = mock.patch.dict(os.environ, {**clean, "HERMES_HOME": str(self.root), "HOME": tmp.name}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        getattr(banks, "_warned", set()).clear()
        self.shared = self.root / "plugin-data" / "kanban-oikos"
        self.use_provider("hindsight")

    def use_provider(self, name):
        (self.root / "config.yaml").write_text(json.dumps({"memory": {"provider": name}}))

    def write_mapping(self, boards, default=None, directory=None):
        directory = directory or self.shared
        directory.mkdir(parents=True, exist_ok=True)
        config = {"boards": boards}
        if default:
            config["default"] = default
        (directory / "config.json").write_text(json.dumps(config))

    def use_profile(self, name):
        home = self.root / "profiles" / name
        home.mkdir(parents=True, exist_ok=True)
        os.environ["HERMES_HOME"] = str(home)
        return home

    def register(self):
        ctx = StubCtx()
        plugin.register(ctx)
        return ctx
