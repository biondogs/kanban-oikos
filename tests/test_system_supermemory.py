import json
import os
import unittest
from pathlib import Path
from unittest import mock

from support import LOGGER, HermesCase, systems

# isort: split
# support makes the plugin and the stubs importable.
from kanban_oikos.api import ServerError
from kanban_oikos.systems import supermemory
from stubs.supermemory import KEY, Stub, configure

TEXT = "Board: ops\nCard: t_1\n\nSummary:\nReplaced the seal, 5 °C.  "


def item(text=TEXT, card="t_1"):
    return {"content": text, "document_id": f"kanban:ops:{card}", "tags": ["agent:alice", "board:ops", "kanban"]}


class SupermemoryCase(HermesCase):
    def setUp(self):
        super().setUp()
        for name in [n for n in os.environ if n.startswith("SUPERMEMORY_")]:
            del os.environ[name]

    def write(self, name, **config):
        path = self.root / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(config))


class WorkerTests(SupermemoryCase):
    def setUp(self):
        super().setUp()
        names = mock.patch.object(systems, "NAMES", ("hindsight", "supermemory"))
        names.start()
        self.addCleanup(names.stop)
        self.use_provider("supermemory")
        self.write_mapping({"ops": {"bank": "space-ops", "system": "supermemory"}})
        os.environ["HERMES_KANBAN_BOARD"] = "ops"

    def test_the_board_wins_over_every_setting_of_the_profile(self):
        self.write("supermemory.json", namespace="own-file")
        self.write("supermemory/config.json", namespace="own-panel")
        os.environ.update(HERMES_KANBAN_TASK="t_1", SUPERMEMORY_NAMESPACE="own-env", SUPERMEMORY_CONTAINER_TAG="own-1x")
        self.register()
        self.assertEqual(os.environ["SUPERMEMORY_NAMESPACE"], "space-ops")
        self.assertEqual(supermemory.session_space(), "space-ops")

    def test_a_chat_keeps_the_namespace_of_its_profile(self):
        self.write("supermemory.json", namespace="own")
        self.register()
        self.assertNotIn("SUPERMEMORY_NAMESPACE", os.environ)
        self.assertEqual(supermemory.session_space(), "own")

    def test_a_name_the_plugin_would_rewrite_is_refused(self):
        self.write_mapping({"ops": {"bank": "ops bank/1"}})
        os.environ.update(HERMES_KANBAN_TASK="t_1", HERMES_KANBAN_BOARD="ops")
        with self.assertLogs(LOGGER, "WARNING"):
            self.register().fire("on_session_start")
        self.assertNotIn("SUPERMEMORY_NAMESPACE", os.environ)


class SettingsTests(SupermemoryCase):
    def test_namespace_is_found_in_the_order_of_the_plugin(self):
        self.assertEqual(supermemory.session_space(), "hermes")
        self.write("supermemory.json", container_tag="file_1x")
        self.assertEqual(supermemory.session_space(), "file_1x")
        self.write("supermemory.json", container_tag="file_1x", namespace="file-{identity}")
        self.assertEqual(supermemory.session_space(), "file-default")
        self.write("supermemory/config.json", namespace=None)
        self.assertEqual(supermemory.session_space(), "file-default")
        self.write("supermemory/config.json", namespace="panel")
        self.assertEqual(supermemory.session_space(), "panel")
        os.environ["SUPERMEMORY_CONTAINER_TAG"] = "env_1x"
        self.assertEqual(supermemory.session_space(), "env_1x")
        os.environ["SUPERMEMORY_NAMESPACE"] = "env"
        self.assertEqual(supermemory.session_space(), "env")

    def test_address_is_found_in_the_order_of_the_plugin(self):
        os.environ["SUPERMEMORY_API_KEY"] = KEY
        self.assertEqual(supermemory.server().api.url, "https://api.supermemory.ai")
        os.environ["SUPERMEMORY_BASE_URL"] = "http://env:6767/"
        self.assertEqual(supermemory.server().api.url, "http://env:6767")
        self.write("supermemory.json", base_url="http://file:6767/")
        self.assertEqual(supermemory.server().api.url, "http://file:6767")

    def test_without_a_key_there_is_no_server_and_one_warning(self):
        self.write("supermemory.json", api_key="the plugin does not read it here")
        with self.assertLogs(LOGGER, "WARNING") as logs:
            self.assertIsNone(supermemory.server())
            self.assertIsNone(supermemory.server())
        self.assertEqual(len(logs.records), 1)

    def test_a_memory_scope_that_splits_the_board_s_bank_must_be_changed(self):
        for scope in (None, "shared"):
            self.write("supermemory.json", memory_scope=scope)
            self.assertIsNone(supermemory.problem("space-ops"))
        for scope in ("user", "Chat "):
            self.write("supermemory.json", memory_scope=scope)
            self.assertIn("set it to shared", supermemory.problem("space-ops"))

    def test_name_problem(self):
        for name in ("space-ops", "a:b_C-1", "x" * 100):
            self.assertIsNone(supermemory.name_problem(name), name)
        for name in ("", "ops bank", "ops/1", "ops.v2", "é", "ops\n", "{identity}", "x" * 101):
            self.assertIsNotNone(supermemory.name_problem(name), name)


class RecordTests(SupermemoryCase):
    def setUp(self):
        super().setUp()
        self.stub = Stub(0, Path(self.shared))
        self.addCleanup(self.stub.httpd.server_close)
        self.addCleanup(self.stub.httpd.shutdown)
        configure(self.root, self.stub.url, "own")
        # Without this, a broken address lookup would send these records to the hosted service.
        os.environ.update(SUPERMEMORY_API_KEY=KEY, SUPERMEMORY_BASE_URL="http://127.0.0.1:1")

    def test_a_record_is_saved_with_its_exact_text(self):
        supermemory.server().save("space-ops", item())
        self.assertEqual(self.stub.records("space-ops"), {"kanban:ops:t_1": TEXT})
        self.assertEqual(self.stub.spaces["space-ops"]["kanban:ops:t_1"]["metadata"], {"tags": item()["tags"]})

    def test_a_later_record_replaces_only_that_card(self):
        for record in (item("blocked"), item("other", card="t_2"), item("completed")):
            supermemory.server().save("space-ops", record)
        self.assertEqual(self.stub.records("space-ops"), {"kanban:ops:t_1": "completed", "kanban:ops:t_2": "other"})

    def test_exists(self):
        self.assertIs(supermemory.server().exists("space-ops"), False)
        supermemory.server().save("space-ops", item())
        self.assertIs(supermemory.server().exists("space-ops"), True)

    def assert_fails(self):
        for request in (lambda s: s.save("space-ops", item()), lambda s: s.exists("space-ops")):
            with self.assertRaises(ServerError) as caught:
                request(supermemory.server())
            for private in (os.environ["SUPERMEMORY_API_KEY"], "127.0.0.1", "seal", "Unauthorized"):
                self.assertNotIn(private, str(caught.exception))

    def test_server_down(self):
        configure(self.root, "http://127.0.0.1:1", "own")
        self.assert_fails()

    def test_wrong_key(self):
        os.environ["SUPERMEMORY_API_KEY"] = "sm_very-private-key"
        self.assert_fails()

    def test_answer_that_is_not_json(self):
        with mock.patch.object(self.stub, "answer", return_value=(200, "<html>seal")):
            self.assert_fails()

    def test_answer_that_does_not_name_the_record(self):
        with mock.patch.object(self.stub, "answer", return_value=(200, {"status": "failed"})), self.assertRaises(ServerError):
            supermemory.server().save("space-ops", item())


if __name__ == "__main__":
    unittest.main()
