import json
import os
import types
import unittest
from unittest import mock

import support
from hermes_constants import get_hermes_home
from kanban_oikos.systems import mem0
from stubs import mem0 as stub
from support import LOGGER, api, systems


def item(card, text):
    return {"content": text, "document_id": f"kanban:ops:{card}", "tags": ["board:ops", "kanban"]}


def fake_provider():
    """The user id by the real plugin's order: mem0.json, then the environment, then what Hermes passes."""
    def load_config():
        path = get_hermes_home() / "mem0.json"
        file = json.loads(path.read_text()) if path.exists() else {}
        env = os.environ.get("MEM0_USER_ID")
        return {"agent_id": "hermes", **({"user_id": env} if env else {}), **{k: v for k, v in file.items() if v}}

    module = types.ModuleType("fake_mem0")
    module._load_config = load_config
    return module


class Mem0Case(support.HermesCase):
    def setUp(self):
        super().setUp()
        for name in [n for n in os.environ if n.startswith("MEM0_")]:
            del os.environ[name]
        self.use_provider("mem0")

    def configure(self, **config):
        (self.root / "mem0.json").write_text(json.dumps(config))


class PinTests(Mem0Case):
    def setUp(self):
        super().setUp()
        self.provider = fake_provider()
        for patch in (mock.patch("plugins.memory.import_provider_module", lambda name: self.provider),
                      mock.patch.object(systems, "NAMES", ("hindsight", "mem0"))):
            patch.start()
            self.addCleanup(patch.stop)
        self.write_mapping({"ops": {"bank": "ops-memory", "system": "mem0"}})

    def session_user(self):
        configured = self.provider._load_config().get("user_id")
        return configured if configured not in (None, "hermes-user") else "uid"

    def test_board_wins_over_every_setting_of_the_profile(self):
        os.environ.update(HERMES_KANBAN_TASK="t_1", HERMES_KANBAN_BOARD="ops")
        for in_file in ({}, {"user_id": "own"}, {"user_id": "hermes-user"}):
            for in_env in ("", "own-env"):
                with self.subTest(file=in_file, env=in_env):
                    self.provider = fake_provider()
                    self.configure(**in_file)
                    os.environ["MEM0_USER_ID"] = in_env
                    self.register()
                    self.assertEqual(self.session_user(), "ops-memory")
                    self.assertEqual(mem0.session_space(), "ops-memory")
                    self.assertEqual(self.provider._load_config()["agent_id"], "hermes")

    def test_chat_is_untouched(self):
        self.configure(user_id="own")
        load = self.provider._load_config
        self.register()
        self.assertIs(self.provider._load_config, load)
        self.assertNotIn("MEM0_USER_ID", os.environ)

    def test_process_started_by_a_worker_drops_the_inherited_user(self):
        mem0.pin("ops-memory")
        self.provider = fake_provider()
        self.register()
        self.assertEqual(self.session_user(), "uid")

    def test_changed_or_missing_plugin_is_a_pin_error(self):
        def missing(name):
            raise ImportError("private detail")

        del self.provider._load_config
        with self.assertRaises(systems.PinError):
            mem0.pin("ops-memory")
        with mock.patch("plugins.memory.import_provider_module", missing), self.assertRaises(systems.PinError) as caught:
            mem0.pin("ops-memory")
        self.assertNotIn("private detail", str(caught.exception))
        self.assertNotIn("MEM0_USER_ID", os.environ)

    def test_names_that_would_lead_elsewhere_are_refused(self):
        self.assertIsNone(mem0.name_problem("ops-memory/1"))
        for name in ("ops memory", " ops", "ops\n", "hermes-user", "*"):
            with self.subTest(name):
                self.assertTrue(mem0.name_problem(name))


class RecordTests(Mem0Case):
    def setUp(self):
        super().setUp()
        self.stub = stub.Stub(0, self.shared)
        self.addCleanup(self.stub.server.server_close)
        self.addCleanup(self.stub.server.shutdown)
        stub.configure(self.root, self.stub.url, "own")
        os.environ["MEM0_API_KEY"] = stub.KEY
        self.server = mem0.server()

    def test_record_keeps_its_exact_text_and_later_ones_replace_it(self):
        text = "Board: ops\n\n  Räume & 'quotes'\n"
        self.server.save("ops-memory", item("t_1", "first"))
        self.server.save("ops-memory", item("t_2", "other card"))
        self.server.save("ops-memory", item("t_1", text))
        self.assertEqual(self.stub.records("ops-memory"), {"kanban:ops:t_1": text, "kanban:ops:t_2": "other card"})
        self.assertEqual(self.stub.traffic(), [])

    def test_same_card_in_another_space_is_another_record(self):
        for space in ("one", "two"):
            self.server.save(space, item("t_1", space))
        self.assertEqual([self.stub.records(s) for s in ("one", "two")], [{"kanban:ops:t_1": s} for s in ("one", "two")])

    def test_extra_copies_are_removed(self):
        for number in range(3):
            self.stub.memories[str(number)] = {"id": str(number), "memory": "old", "metadata": {},
                                               "user_id": "ops-memory", "run_id": "kanban:ops:t_1"}
        self.server.save("ops-memory", item("t_1", "new"))
        self.assertEqual([m["memory"] for m in self.stub.memories.values()], ["new"])

    def test_exists_cannot_tell_an_unknown_space_from_an_empty_one(self):
        self.assertIsNone(self.server.exists("ops-memory"))
        self.server.save("ops-memory", item("t_1", "text"))
        self.assertIs(self.server.exists("ops-memory"), True)

    def assert_fails(self, server):
        for call in (lambda: server.save("ops-memory", item("t_1", "private text")), lambda: server.exists("ops-memory")):
            with self.assertRaises(api.ServerError) as caught:
                call()
            for private in ("very-private-key", "private text", "127.0.0.1", "Invalid API key"):
                self.assertNotIn(private, str(caught.exception))

    def test_server_down_or_wrong_key(self):
        os.environ["MEM0_API_KEY"] = "very-private-key"
        self.assert_fails(mem0.server())
        self.configure(host="http://127.0.0.1:1", api_key="very-private-key")
        self.assert_fails(mem0.server())

    def test_bad_answers(self):
        for answer in ({}, {"results": None}, {"results": ["x"]}, {"results": [{"memory": "no id"}]}):
            with self.subTest(answer), mock.patch.object(api.Api, "request", return_value=answer):
                self.assert_fails(self.server)

    def test_record_the_server_did_not_store(self):
        with (mock.patch.object(api.Api, "request", return_value={"results": []}),
              self.assertRaisesRegex(api.ServerError, "did not accept")):
            self.server.save("ops-memory", item("t_1", "text"))


class SettingsTests(Mem0Case):
    def test_file_wins_over_the_environment_unless_empty(self):
        os.environ.update(MEM0_HOST="http://env", MEM0_API_KEY="env-key")
        self.assertEqual(mem0.server().api, api.Api("http://env", {"X-API-Key": "env-key"}))
        self.configure(host="http://file/", api_key="")
        self.assertEqual(mem0.server().api, api.Api("http://file", {"X-API-Key": "env-key"}))
        self.configure(host="http://file", api_key="file-key")
        self.assertEqual(mem0.server().api, api.Api("http://file", {"X-API-Key": "file-key"}))

    def test_server_without_a_key(self):
        self.configure(host="http://file")
        self.assertEqual(mem0.server().api.headers, {})

    def test_cloud_and_oss_warn_once_and_save_nothing(self):
        for config in ({"api_key": "k"}, {"mode": "oss", "host": "http://file"}):
            self.configure(**config)
            with self.subTest(config), self.assertLogs(LOGGER, "WARNING") as logs:
                self.assertIsNone(mem0.server())
                self.assertIsNone(mem0.server())
            self.assertEqual(len(logs.records), 1)

    def test_session_space_without_a_board(self):
        self.assertRegex(mem0.session_space(), r"^[us]id:")
        os.environ["MEM0_USER_ID"] = "env"
        self.assertEqual(mem0.session_space(), "env")
        self.configure(user_id="file")
        self.assertEqual(mem0.session_space(), "file")
        self.configure(user_id="hermes-user")
        self.assertRegex(mem0.session_space(), r"^[us]id:")

    def test_only_local_storage_is_noted(self):
        self.configure(host="http://file", user_id="own")
        self.assertEqual(mem0.notes(), [])
        self.configure(mode="oss", oss={"vector_store": {"provider": "qdrant", "config": {"path": "/data"}}})
        self.assertRegex(mem0.notes()[0], "one process at a time")
        for store in ({"provider": "qdrant", "config": {"url": "http://file"}}, {"provider": "pgvector"}):
            self.configure(mode="oss", oss={"vector_store": store})
            self.assertEqual(mem0.notes(), [])


if __name__ == "__main__":
    unittest.main()
