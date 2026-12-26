import json
import os
import unittest
from unittest import mock

from kanban_oikos import cli
from kanban_oikos.api import ServerError
from support import LOGGER, hermes_host, systems
from test_commands import CommandCase


class FakeSystem:
    """Stands in for mem0. It keeps what it is told."""

    def __init__(self):
        self.pinned, self.saved, self.usable, self.known = [], [], True, True

    def pin(self, space):
        self.pinned.append(space)

    def problem(self, space):
        return "connect it first" if space == "unconnected" else None

    def server(self):
        return self if self.usable else None

    def save(self, space, item):
        self.saved.append((space, item["document_id"]))

    def exists(self, space):
        return self.known

    def session_space(self):
        return "own"

    def notes(self):
        return ["a note of the system"]

    def name_problem(self, space):
        return "no spaces, please" if " " in space else None


class SystemTests(CommandCase):
    def setUp(self):
        super().setUp()
        self.fake = FakeSystem()
        get = systems.get
        patch = mock.patch.object(systems, "get", lambda name: self.fake if name == "mem0" else get(name))
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("HINDSIGHT_BANK_ID", None)

    def worker(self, board="ops"):
        os.environ.update(HERMES_KANBAN_TASK="t_1", HERMES_KANBAN_BOARD=board)

    def test_worker_is_pinned_in_the_system_of_its_profile(self):
        self.write_mapping({"ops": {"bank": "ops-memory", "mapped_at": 1}})
        self.use_provider("mem0")
        self.worker()
        ctx = self.register()
        self.assertEqual(self.fake.pinned, ["ops-memory"])
        with self.assertLogs(LOGGER, "INFO") as logs:
            ctx.fire("on_session_start")
        self.assertIn("uses bank 'ops-memory'", logs.output[0])

    def test_nothing_is_claimed_for_an_agent_without_a_supported_system(self):
        for name in ("", "unheard-of"):
            self.use_provider(name)
            self.worker()
            with self.assertNoLogs(LOGGER, "INFO"):
                self.register().fire("on_session_start")

    def test_missing_connection_is_logged_and_nothing_is_claimed(self):
        self.write_mapping({"ops": {"bank": "unconnected", "mapped_at": 1}})
        self.use_provider("mem0")
        self.worker()
        with self.assertLogs(LOGGER, "INFO") as logs:
            self.register().fire("on_session_start")
        [line] = logs.output
        self.assertRegex(line, "WARNING.*connect it first")

    def test_bank_name_that_the_agents_system_refuses(self):
        self.write_mapping({"ops": {"bank": "two words", "mapped_at": 1}})
        self.use_provider("mem0")
        self.worker()
        with self.assertLogs(LOGGER, "WARNING") as logs:
            self.register().fire("on_session_start")
        self.assertIn("no spaces, please", logs.output[0])
        self.assertEqual(self.fake.pinned, [])

    def test_check_notes_a_bank_name_that_the_agents_system_refuses(self):
        self.write_mapping({"ops": {"bank": "two words", "mapped_at": 1}})
        home = self.root / "profiles" / "alice"
        home.mkdir(parents=True)
        (home / "plugins" / "kanban-oikos").mkdir(parents=True)
        (home / "plugins" / "kanban-oikos" / "plugin.yaml").write_text("name: kanban-oikos\n")
        (home / "config.yaml").write_text(json.dumps({"plugins": {"enabled": ["kanban-oikos"]}, "memory": {"provider": "mem0"}}))
        self.card(assignee="alice")
        self.assertRegex(self.run_cli("check")[1], "note .*keeps its own memory: no spaces, please")

    def test_card_goes_to_the_system_of_its_board(self):
        self.write_mapping({"ops": {"bank": "b", "system": "mem0", "mapped_at": 1}, "free": {"bank": "ops bank/1", "mapped_at": 1}})
        first, second = self.card(), self.card(board="free")
        self.complete(first)
        self.complete(second, board="free")
        self.assertEqual(self.fake.saved, [("b", f"kanban:ops:{first}")])
        self.assertEqual(self.saved_ids(), [second])
        self.assertEqual([r["system"] for r in self.receipts()], ["hindsight", "mem0"])

    def test_board_with_an_unknown_system_saves_nothing_and_warns(self):
        self.write_mapping({"ops": {"bank": "b", "system": "unheard-of", "mapped_at": 1}})
        with self.assertLogs(LOGGER, "WARNING") as logs:
            self.complete(self.card())
        self.assertIn("unheard-of", logs.output[0])
        code, text = self.run_cli("check")
        self.assertEqual(code, 1)
        self.assertIn("unknown memory system", text)

    def test_same_name_in_another_system_is_another_place(self):
        self.write_mapping({"ops": {"bank": "b", "mapped_at": 1}})
        task_id = self.card()
        self.complete(task_id)
        self.assertEqual(self.run_cli("set-board", "ops", "b", "--system", "mem0")[0], 0)
        self.assertGreater(self.mapping()["boards"]["ops"]["mapped_at"], 1)
        self.assertIn("saved 1, failed 0", self.run_cli("sync", "--all")[1])
        self.assertIn("saved 0, failed 0", self.run_cli("sync", "--all")[1])
        self.assertEqual(self.fake.saved, [("b", f"kanban:ops:{task_id}")])

    def test_set_board_keeps_the_system_and_refuses_a_bad_name(self):
        self.run_cli("set-board", "ops", "one", "--system", "mem0")
        self.run_cli("set-board", "ops", "two")
        self.assertEqual(self.mapping()["boards"]["ops"]["system"], "mem0")
        code, text = self.run_cli("set-board", "ops", "t w o")
        self.assertEqual(code, 1)
        self.assertIn("no spaces, please", text)
        self.assertEqual(self.mapping()["boards"]["ops"]["bank"], "two")

    def test_sync_goes_on_past_a_system_this_profile_cannot_use(self):
        self.write_mapping({"ops": {"bank": "b", "system": "mem0", "mapped_at": 1}, "free": {"bank": "ops bank/1", "mapped_at": 1}})
        self.fake.usable = False
        self.missed()
        reachable = self.missed(board="free")
        code, text = self.run_cli("sync")
        self.assertEqual(code, 1)
        self.assertIn("no usable mem0 server", text)
        self.assertEqual(self.saved_ids(), [reachable])

    def test_sync_gives_up_on_a_system_that_is_down_and_not_on_the_others(self):
        self.write_mapping({"free": {"bank": "b", "system": "mem0", "mapped_at": 1}, "ops": {"bank": "ops bank/1", "mapped_at": 1}})
        for _ in range(cli.SYNC_FAILURE_LIMIT + 2):
            self.missed(board="free")
        reachable = self.missed()
        with mock.patch.object(self.fake, "save", side_effect=ServerError("down"), create=True) as save, \
                self.assertLogs(LOGGER, "WARNING"):
            code, text = self.run_cli("sync")
        self.assertEqual(code, 1)
        self.assertIn("mem0: stopped after", text)
        self.assertEqual(save.call_count, cli.SYNC_FAILURE_LIMIT)
        self.assertEqual(self.saved_ids(), [reachable])

    def test_check_reaches_a_system_through_the_profile_that_uses_it(self):
        self.write_mapping({"ops": {"bank": "b", "system": "mem0", "mapped_at": 1}})
        plugin = self.root / "profiles" / "alice" / "plugins" / "kanban-oikos"
        plugin.mkdir(parents=True)
        (plugin / "plugin.yaml").write_text("name: kanban-oikos\n")
        (self.root / "profiles" / "alice" / "config.yaml").write_text('{"plugins": {"enabled": ["kanban-oikos"]}}')
        self.card(assignee="alice")
        active = {"home": None}
        self.fake.server = lambda: self.fake if hermes_host.active_profile() == "alice" else active.update(home="asked")
        self.assertNotIn("bank not checked", self.run_cli("check")[1])
        self.assertEqual(active["home"], "asked")

    def test_check_says_what_each_profile_gets(self):
        self.write_mapping({"ops": {"bank": "b", "system": "mem0", "mapped_at": 1}})
        home = self.root / "profiles" / "alice"
        for name in ("kanban-oikos", "mem0"):
            (home / "plugins" / name).mkdir(parents=True)
            (home / "plugins" / name / "plugin.yaml").write_text(f"name: {name}\n")
        self.card(assignee="alice")

        def check(provider):
            (home / "config.yaml").write_text(json.dumps({"plugins": {"enabled": ["kanban-oikos"]}, "memory": {"provider": provider}}))
            return self.run_cli("check")

        code, text = check("mem0")
        self.assertEqual(code, 0, text)
        self.assertIn("a note of the system", text)
        code, text = check("retaindb")
        self.assertEqual(code, 0, text)
        self.assertRegex(text, "note .*memory system is retaindb.*cannot read.*still saved")
        self.fake.known = None
        code, text = check("mem0")
        self.assertEqual(code, 0, text)
        self.assertRegex(text, "note .*does not tell whether")
        self.fake.known = False
        self.assertEqual(check("mem0")[0], 1)
        self.fake.known = True
        self.write_mapping({"ops": {"bank": "unconnected", "system": "mem0", "mapped_at": 1}})
        code, text = check("mem0")
        self.assertEqual(code, 1)
        self.assertRegex(text, "MISSING +profile alice: connect it first")


if __name__ == "__main__":
    unittest.main()
