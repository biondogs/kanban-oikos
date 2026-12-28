import json
import os
import unittest
from unittest import mock

import support
from kanban_oikos.systems import mem0
from stubs import mem0 as stub
from support import LOGGER, api, banks


def item(card, text):
    return {"content": text, "document_id": f"kanban:ops:{card}", "tags": ["board:ops", "kanban"]}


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
        self.write_mapping({"ops": {"bank": "ops-memory", "system": "mem0"}})

    def worker(self):
        os.environ.update(HERMES_KANBAN_TASK="t_1", HERMES_KANBAN_BOARD="ops")
        return self.register()

    def test_board_wins_over_the_profile_s_user_in_the_environment(self):
        for own in ("", "own-env"):
            with self.subTest(own):
                os.environ["MEM0_USER_ID"] = own
                self.worker()
                self.assertEqual((os.environ["MEM0_USER_ID"], mem0.session_space()), ("ops-memory", "ops-memory"))
                self.assertIsNone(mem0.problem("ops-memory"))

    def test_a_user_id_in_the_file_is_named_as_the_reason(self):
        for in_file in ("own", "hermes-user"):
            with self.subTest(in_file):
                banks._warned.clear()
                self.configure(user_id=in_file)
                self.assertIn("mem0.json", mem0.problem("ops-memory"))
                with self.assertLogs(LOGGER, "WARNING") as logs:
                    self.worker().fire("on_session_start")
                self.assertIn("mem0.json", logs.output[0])
        self.configure(user_id="")
        self.assertIsNone(mem0.problem("ops-memory"))

    def test_chat_is_untouched_and_drops_what_a_worker_set(self):
        self.register()
        self.assertNotIn("MEM0_USER_ID", os.environ)
        mem0.pin("ops-memory")
        self.register()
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
        self.configure(host="http://127.0.0.1:1")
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
        self.configure(host="http://file", api_key="file-key")  # a key in the file is not used
        self.assertEqual(mem0.server().api, api.Api("http://file", {"X-API-Key": "env-key"}))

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
        self.assertEqual(mem0.session_space(), "chosen by Hermes")
        os.environ["MEM0_USER_ID"] = "env"
        self.assertEqual(mem0.session_space(), "env")
        self.configure(user_id="file")
        self.assertEqual(mem0.session_space(), "file")
        self.configure(user_id="hermes-user")
        self.assertEqual(mem0.session_space(), "chosen by Hermes")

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
