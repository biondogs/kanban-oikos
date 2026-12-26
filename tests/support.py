"""Shared fixtures. These tests run the plugin against real Hermes modules and real board databases."""

import argparse
import contextlib
import dataclasses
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
from hermes_sdk.services import Profiles
from hermes_sdk.surface import PromptSession
from hermes_sdk.testing import FakeRedaction, FakeSecrets, FakeServices, TestHost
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
from kanban_oikos import host as hermes_host
from kanban_oikos.systems import hindsight  # noqa: F401
from stub_server import StubServer  # noqa: F401

LOGGER = "kanban_oikos"
PLUGIN = "kanban-oikos"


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


class Secrets(FakeSecrets):
    """The environment, as a process without a gateway sees it."""

    def get(self, name):
        return os.environ.get(name)


class Redaction(FakeRedaction):
    def redact(self, text):
        from agent.redact import redact_sensitive_text

        return redact_sensitive_text(text, force=True)


class LocalServices(FakeServices):
    """The services of the profile at *home*, below a throwaway Hermes root."""

    def __init__(self, home):
        named = home.parent.name == "profiles"
        self.folder = home.parent if named else home / "profiles"
        super().__init__(profile_home=home, profile=home.name if named else "default", secrets=Secrets(), redaction=Redaction())

    def to_services(self):
        bound = super().to_services()

        def profiles():
            return Profiles(("default", *sorted(p.name for p in self.folder.glob("*"))), bound._profiles().active)

        return dataclasses.replace(bound, _profiles=profiles)


def run_kanban(args):
    """Hermes' own `hermes kanban`, in this process."""
    from hermes_cli.kanban import kanban_command
    from hermes_cli.kanban_parser import build_parser

    parser = argparse.ArgumentParser()
    build_parser(parser.add_subparsers())
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        status = kanban_command(parser.parse_args(["kanban", *args]))
    return status, out.getvalue()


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
        commands = mock.patch.object(hermes_host, "hermes", self.hermes)
        commands.start()
        self.addCleanup(commands.stop)
        services = LocalServices(self.root)
        self.addCleanup(services.dispose)
        hermes_host.start(services.to_services())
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
        if hasattr(self, "ctx"):
            self.ctx = self.register()
        return home

    def home_of(self, profile):
        return self.root if profile == "default" else self.root / "profiles" / profile

    def hermes(self, *args, profile=None):
        """The commands this plugin runs, without starting a process. test_host.py covers how they are started."""
        home = self.home_of(profile or hermes_host.active_profile())
        config = json.loads((home / "config.yaml").read_text()) if (home / "config.yaml").exists() else {}
        installed = {p.parent.name for p in (home / "plugins").glob("*/plugin.yaml")}
        enabled = PLUGIN in (config.get("plugins") or {}).get("enabled", []) and PLUGIN in installed
        status, text = 1, ""
        if args[0] == "kanban":
            status, text = run_kanban(args[1:])
        elif args[:2] == ("config", "get"):
            for key in args[2].split("."):
                config = config.get(key) if isinstance(config, dict) else None
            status, text = int(config is None), json.dumps(config)
        elif args[:2] == ("plugins", "list"):
            status, text = 0, json.dumps([{"name": name, "status": "enabled" if name != PLUGIN or enabled else "not enabled"}
                                          for name in installed])
        elif args[0] == PLUGIN and enabled:
            before = hermes_host._started
            status, text = self.register(home).cli(*args[1:])
            hermes_host.start(before)
        if status:
            raise hermes_host.HermesError(f"hermes {args[0]} exited with {status}")
        return json.JSONDecoder().raw_decode(text)[0]  # cli() adds what went to stderr

    def register(self, home=None):
        """The plugin as Hermes starts it in a process with the current environment."""
        host = Host(plugin.plugin, plugin_id=PLUGIN, services=LocalServices(home or Path(os.environ["HERMES_HOME"])))
        self.addCleanup(host.dispose)
        return host.__enter__()
