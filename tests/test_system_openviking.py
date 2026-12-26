import json
import os
import threading
import unittest
from unittest import mock

from support import LOGGER, HermesCase, StubServer, api, systems  # isort: skip  (it makes the next two importable)
from agent.runtime_scope import bind_profile_scope
from kanban_oikos.systems import openviking
from stubs.openviking import KEY, Stub

ITEM = {"content": "Board: ops\n\n\tCafé <!-- a comment -->\n\nlast line", "document_id": "kanban:ops:t_1", "tags": ["kanban"]}


class OpenVikingCase(HermesCase):
    def setUp(self):
        super().setUp()
        for name in [n for n in os.environ if n.startswith("OPENVIKING_")]:
            del os.environ[name]
        self.configure()

    def configure(self, _env="", _mcp=None, **settings):
        (self.root / "config.yaml").write_text(json.dumps({
            "memory": {"provider": "openviking", "openviking": settings}, "mcp_servers": _mcp or {}}))
        (self.root / ".env").write_text(_env)

    def link(self, _env="", _settings=None, **values):
        path = self.root / "ovcli.conf.mine"
        path.write_text(json.dumps(values))
        self.configure(_env, use_ovcli_config=True, ovcli_config_path=str(path), **_settings or {})

    def connection(self):
        with bind_profile_scope(str(self.root)):
            return openviking.connection()


class PinTests(OpenVikingCase):
    def setUp(self):
        super().setUp()
        self.write_mapping({"ops": {"bank": "space-ops", "system": "openviking"}})
        names = mock.patch.object(systems, "NAMES", ("openviking",))
        names.start()
        self.addCleanup(names.stop)

    def worker(self):
        os.environ.update(HERMES_KANBAN_TASK="t_1", HERMES_KANBAN_BOARD="ops")
        self.register()

    def test_pin_wins_over_config_yaml_and_a_linked_ovcli_conf(self):
        for set_up in (lambda: self.configure(account="own"),
                       lambda: self.link(api_key="root", root_api_key="root", account="own"),
                       lambda: self.configure("OPENVIKING_API_KEY=root\n", account="own")):
            set_up()
            os.environ.pop("OPENVIKING_ACCOUNT", None)
            with bind_profile_scope(str(self.root)):
                self.assertEqual(openviking.session_space(), "own")
                self.worker()
                self.assertEqual(openviking.session_space(), "space-ops")

    def assert_refused(self, reason):
        with bind_profile_scope(str(self.root)), self.assertRaises(systems.PinError) as caught:
            openviking.pin("space-ops")
        self.assertIn(reason, str(caught.exception))
        self.assertNotIn("private", str(caught.exception))
        self.assertNotIn("OPENVIKING_ACCOUNT", os.environ)

    def test_account_in_the_env_file_is_refused_even_when_empty(self):
        for value in ("private-own", ""):
            with self.subTest(value):
                self.configure(f"OPENVIKING_ACCOUNT={value}\n")
                self.assert_refused(".env")

    def test_quick_local_is_refused(self):
        self.configure(deployment="quick_local", use_ovcli_config=True)
        self.assert_refused("quick_local")

    def test_user_key_is_refused(self):
        self.configure("OPENVIKING_API_KEY=private-key\n")
        self.assert_refused("API key")
        self.link(api_key="private-key", _settings={"account": "own"})
        self.assert_refused("API key")

    def test_chat_outside_a_worker_is_untouched(self):
        self.register()
        self.assertNotIn("OPENVIKING_ACCOUNT", os.environ)
        os.environ["OPENVIKING_ACCOUNT"] = "mine"
        self.register()
        self.assertEqual(os.environ["OPENVIKING_ACCOUNT"], "mine")


class ConnectionTests(OpenVikingCase):
    def test_defaults(self):
        found = self.connection()
        self.assertEqual((found.url, found.key, found.account, found.user), ("http://127.0.0.1:1933", "", "default", "default"))

    def test_environment_then_ovcli_conf_then_config_yaml(self):
        yaml = {"endpoint": "http://yaml", "account": "yaml", "user": "yaml", "api_key": "never read"}
        self.configure(**yaml)
        found = self.connection()
        self.assertEqual((found.url, found.key, found.account, found.user), ("http://yaml", "", "yaml", "yaml"))
        linked = {"url": "http://linked/", "root_api_key": "linked", "account_id": "linked", "user": "linked"}
        self.link(**linked, _settings=yaml)
        found = self.connection()
        self.assertEqual((found.url, found.key, found.account, found.user), ("http://linked", "linked", "linked", "linked"))
        self.link("OPENVIKING_ENDPOINT=localhost\nOPENVIKING_API_KEY=env\nOPENVIKING_ACCOUNT=env\nOPENVIKING_USER=\n", **linked)
        found = self.connection()
        self.assertEqual((found.url, found.key, found.account, found.user), ("http://localhost:1933", "env", "env", "default"))

    def test_ovcli_conf_counts_only_when_linked(self):
        self.link(url="http://linked")
        path = json.loads((self.root / "config.yaml").read_text())["memory"]["openviking"]["ovcli_config_path"]
        self.configure(ovcli_config_path=path)
        self.assertEqual(self.connection().url, "http://127.0.0.1:1933")

    def test_quick_local_reads_its_own_file_and_no_variable(self):
        self.configure("OPENVIKING_ENDPOINT=http://env\nOPENVIKING_API_KEY=env\n", deployment="quick_local")
        (self.root / "openviking").mkdir()
        (self.root / "openviking" / "ovcli.conf").write_text(json.dumps(
            {"url": "http://127.0.0.1:1940", "api_key": "managed", "root_api_key": "managed"}))
        found = self.connection()
        self.assertEqual((found.url, found.key, found.user_key), ("http://127.0.0.1:1940", "managed", False))

    def test_extra_headers_cannot_choose_an_account(self):
        self.configure('OPENVIKING_EXTRA_HEADERS={"X-Gateway": 1, "x-openviking-account": "other"}\n')
        self.assertEqual(self.connection().headers, {"X-Gateway": "1"})


class RecordTests(OpenVikingCase):
    def setUp(self):
        super().setUp()
        self.stub = Stub(0, self.root)
        self.addCleanup(self.stub.server.server_close)
        self.addCleanup(self.stub.server.shutdown)

    def server(self, url, key=KEY):
        self.link(url=url, root_api_key=key, account="own", user="me")
        return openviking.server()

    def test_record_keeps_its_text_and_is_replaced_by_the_next_one(self):
        server = self.server(self.stub.url)
        server.save("space-ops", ITEM)
        server.save("space-ops", {**ITEM, "document_id": "kanban:ops:t_2"})
        self.assertEqual(self.stub.records("space-ops"), {"kanban:ops:t_1": ITEM["content"], "kanban:ops:t_2": ITEM["content"]})
        server.save("space-ops", {**ITEM, "content": "second"})
        self.assertEqual(self.stub.records("space-ops"), {"kanban:ops:t_1": "second", "kanban:ops:t_2": ITEM["content"]})
        self.assertEqual({uri.split("/memories")[0] for _, uri in self.stub.files}, {"viking://user/me"})
        self.assertIsNone(server.exists("space-ops"))

    def assert_fails(self, server, reason):
        with self.assertRaises(api.ServerError) as caught:
            server.save("space-ops", ITEM)
        self.assertRegex(str(caught.exception), reason)
        for private in ("private-key", "127.0.0.1", "last line", "stub says no", "Invalid API Key"):
            self.assertNotIn(private, str(caught.exception))
        self.assertNotIn("private-key", repr(server))

    def test_wrong_key_and_server_down(self):
        self.assert_fails(self.server(self.stub.url, "private-key"), "^HTTP 401$")
        self.assert_fails(self.server("http://127.0.0.1:1", "private-key"), "^ConnectionRefusedError$")

    def test_bad_answers(self):
        double = StubServer()
        threading.Thread(target=double.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(double.server_close)
        self.addCleanup(double.shutdown)
        # Below this path the double answers as its mode says.
        server = self.server(double.url + "/v1/default/banks", "private-key")
        for mode, reason in (("error", "^HTTP 500$"), ("bad_json", "^JSONDecodeError$"), ("refused", "did not accept")):
            with self.subTest(mode):
                double.mode = mode
                self.assert_fails(server, reason)

    def test_user_key_saves_nothing_and_warns(self):
        self.link(url=self.stub.url, api_key="private-key")
        with self.assertLogs(LOGGER, "WARNING") as logs:
            self.assertIsNone(openviking.server())
        self.assertNotIn("private-key", logs.output[0])


class NoteTests(OpenVikingCase):
    def notes(self):
        with bind_profile_scope(str(self.root)):
            return "\n".join(openviking.notes())

    def test_only_the_queue_is_noted_for_a_profile_that_boards_can_use(self):
        self.configure(account="own")
        self.assertRegex(self.notes(), r"^turns queued .* next session$")

    def test_every_setting_that_beats_the_board_is_noted(self):
        self.configure("OPENVIKING_ACCOUNT=own\n", {"openviking": {"url": "http://x/mcp"}})
        self.assertRegex(self.notes(), r"(?s)\.env.*mcp_servers\.openviking.*queued")
        self.configure(deployment="quick_local")
        self.assertIn("quick_local", self.notes())
        self.configure("OPENVIKING_API_KEY=private-key\n")
        self.assertIn("API key", self.notes())
        self.assertNotIn("private-key", self.notes())

    def test_name_problem(self):
        for name in ("ops", "Ops-1_a.b@c"):
            self.assertIsNone(openviking.name_problem(name))
        for name in ("", "_ops", "a b", "a:b", "a/b", "a@b@c", "é", "ops\n"):
            with self.subTest(name):
                self.assertIn("account name", openviking.name_problem(name))


if __name__ == "__main__":
    unittest.main()
