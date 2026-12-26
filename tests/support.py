"""Shared fixtures. These tests run the plugin against real Hermes modules and real board databases."""

import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hermes_sdk import ToolError
from hermes_sdk.surface import PromptSession
from hermes_sdk.testing import TestHost
from hermes_sdk.tools import ArgumentError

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


# What Hermes always sends with these events.
EVENTS = {
    "on_session_start": {"session_id": "s", "model": "m", "platform": "cli"},
    "pre_llm_call": {"session_id": "s", "user_message": "work kanban task t_1", "conversation_history": [], "is_first_turn": True},
    "kanban_task_completed": {"profile_name": "default"},
    "kanban_task_blocked": {"profile_name": "default"},
}


class Host(TestHost):
    """The SDK's own offline host, with short names for what these tests do."""

    def fire(self, event, **payload):
        [answer] = self.fire_hook(event, {**EVENTS[event], **payload})
        return answer

    def tool(self, name, /, **arguments):
        try:
            answer = self.call_tool(name, arguments)
        except ArgumentError as exc:
            return {"error": str(exc)}
        return {"error": answer.message} if isinstance(answer, ToolError) else answer

    def cli(self, name, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            result = self.run_command(f"kanban-oikos {name}", argv)
        return result.status, out.getvalue() + err.getvalue()

    def instructions(self):
        """What the plugin adds to a new session's system prompt."""
        [section] = self.plugin.surfaces
        return section.content(PromptSession())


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
        """The plugin as Hermes starts it in a process with the current environment."""
        host = Host(plugin.plugin, plugin_id="kanban-oikos")
        self.addCleanup(host.dispose)
        return host.__enter__()
