import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from support import ROOT, LocalServices
from support import hermes_host as host


class CommandTests(unittest.TestCase):
    """How `hermes` is run, with a program of that name that says what each test needs."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        path = mock.patch.dict(os.environ, {"PATH": str(self.folder)})
        path.start()
        self.addCleanup(path.stop)
        services = LocalServices(self.folder / "profiles" / "alice")
        self.addCleanup(services.dispose)
        host.start(services.to_services())

    def program(self, body):
        file = self.folder / "hermes"
        file.write_text(f"#!{sys.executable}\nimport json, sys\n{body}\n")
        file.chmod(file.stat().st_mode | stat.S_IXUSR)

    def test_answer_of_the_active_or_a_named_profile(self):
        self.program("print(json.dumps(sys.argv[1:], indent=2))")
        self.assertEqual(host.hermes("kanban", "list"), ["-p", "alice", "kanban", "list"])
        self.assertEqual(host.hermes("kanban", profile="default"), ["-p", "default", "kanban"])

    def test_memory_settings_of_this_profile_stay_here(self):
        """Every setting that plugin.yaml lists, since they are what the plugin can ask for."""
        manifest = (ROOT / "plugin.yaml").read_text().split("optional_env:")[1].split("provides_tools:")[0]
        names = [line.removeprefix("  - ") for line in manifest.strip("\n").splitlines()]
        self.assertIn("HINDSIGHT_API_KEY", names)
        os.environ.update(dict.fromkeys(names, "ours"), HERMES_KANBAN_HOME="/kept")
        self.program("import os; print(json.dumps(dict(os.environ)))")
        env = host.hermes("x", profile="default")
        self.assertEqual([name for name in names if name in env], [])
        self.assertEqual(env["HERMES_KANBAN_HOME"], "/kept")

    def test_lines_of_other_plugins_before_the_answer(self):
        self.program('print("[otel] ready\\n{oops\\nhello"); print(json.dumps({"a": [1]}, indent=2)); print("bye")')
        self.assertEqual(host.hermes("x"), {"a": [1]})

    def test_failures_say_nothing_private(self):
        private = "secret card text"
        for body in (f"print('{private}'); sys.exit('{private}')", f"print('{private}')"):
            self.program(body)
            with self.assertRaises(host.HermesError) as caught:
                host.hermes("kanban", private)
            self.assertNotIn(private, str(caught.exception))

    def test_answer_of_a_command_that_failed_does_not_count(self):
        self.program("print('{}'); sys.exit(1)")
        with self.assertRaises(host.HermesError):
            host.hermes("kanban")

    def test_no_program(self):
        with self.assertRaises(host.HermesError):
            host.hermes("kanban")

    def test_slow_command(self):
        self.program("")
        with mock.patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("hermes", 1)), \
                self.assertRaises(host.HermesError):
            host.hermes("kanban")

    def test_setting_that_is_absent_or_no_section(self):
        self.program("sys.exit(1)")
        self.assertEqual(host.setting("memory"), {})
        self.program(f"print({json.dumps(json.dumps(['a']))})")
        self.assertEqual(host.setting("memory"), {})


class ProfileTests(unittest.TestCase):
    def services(self, home):
        services = LocalServices(home)
        self.addCleanup(services.dispose)
        return services.to_services()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("HERMES_KANBAN_HOME", None)

    def test_boards_are_shared_by_every_profile(self):
        for home in (self.root, self.root / "profiles" / "alice"):
            host.start(self.services(home))
            self.assertEqual(host.kanban_home(), self.root)
        os.environ["HERMES_KANBAN_HOME"] = "/elsewhere"
        self.assertEqual(host.kanban_home(), Path("/elsewhere"))

    def test_a_call_brings_its_own_profile(self):
        host.start(self.services(self.root))
        with host.serving(self.services(self.root / "profiles" / "bob")):
            self.assertEqual(host.active_profile(), "bob")
        self.assertEqual(host.active_profile(), "default")


if __name__ == "__main__":
    unittest.main()
