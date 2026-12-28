import importlib.util
import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from support import LOGGER, ROOT, HermesCase, api, banks

honcho = importlib.import_module("kanban_oikos.systems.honcho")
# Not by its own name, which is also that of the package the real plugin imports.
_spec = importlib.util.spec_from_file_location("honcho_stub", ROOT / "test" / "e2e" / "stubs" / "honcho.py")
stub = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(stub)
KEY = stub.KEY


class HonchoCase(HermesCase):
    def setUp(self):
        super().setUp()
        for name in [n for n in os.environ if n.startswith("HONCHO_")]:
            del os.environ[name]
        os.environ["HONCHO_API_KEY"] = KEY
        self.use_provider("honcho")

    def settings(self, _boards=None, **block):
        """honcho.json with the profile's own block and those that the operator added for boards."""
        (self.root / "honcho.json").write_text(json.dumps({"hosts": {"hermes": block, **(_boards or {})}}))


def board_block(**changes):
    return {"schemaVersion": 2, "workspace": "board", "memoryFilesUploaded": "no", **changes}


class PinTests(HonchoCase):
    def setUp(self):
        super().setUp()
        self.write_mapping({"ops": {"bank": "board", "system": "honcho"}})

    def worker(self):
        os.environ.pop("HERMES_HONCHO_HOST", None)
        os.environ.update(HERMES_KANBAN_TASK="t_1", HERMES_KANBAN_BOARD="ops")
        return self.register()

    def test_a_worker_gets_the_block_of_its_board(self):
        self.settings(_boards={"board": board_block()}, workspace="own")
        self.assertEqual(honcho.session_space(), "own")
        ctx = self.worker()
        self.assertEqual((os.environ["HERMES_HONCHO_HOST"], honcho.session_space()), ("board", "board"))
        with self.assertLogs(LOGGER, "INFO") as logs:
            ctx.fire("on_session_start")
        self.assertIn("uses bank 'board'", logs.output[0])

    def test_without_a_usable_block_the_agent_keeps_its_own_memory_and_the_reason_is_logged(self):
        for reason, boards in {"no block hosts.board": {}, '"schemaVersion": 2': {"board": board_block(schemaVersion=1)},
                               '"workspace": "board"': {"board": board_block(workspace="else")},
                               "turned off": {"board": board_block(enabled=False)}}.items():
            with self.subTest(reason):
                banks._warned.clear()
                self.settings(_boards=boards)
                self.assertIn(reason, honcho.problem("board"))
                ctx = self.worker()
                self.assertNotIn("HERMES_HONCHO_HOST", os.environ)
                with self.assertLogs(LOGGER, "WARNING") as logs:
                    ctx.fire("on_session_start")
                self.assertIn(reason, logs.output[0])

    def test_a_key_in_honcho_json_is_not_used(self):
        del os.environ["HONCHO_API_KEY"]
        self.settings(_boards={"board": board_block(apiKey="from-file")}, apiKey="from-file")
        self.assertIn("no HONCHO_API_KEY", honcho.problem("board"))
        self.assertIsNone(honcho.server())
        self.settings(_boards={"board": board_block(apiKey="from-file", baseUrl="http://board")})
        self.assertIsNone(honcho.problem("board"))
        self.assertEqual(honcho.Honcho(honcho._blocks(), "hermes")._api("board").headers, {})

    def test_a_chat_is_untouched(self):
        self.settings(_boards={"board": board_block()})
        self.register()
        self.assertNotIn("HERMES_HONCHO_HOST", os.environ)

    def test_upload_of_private_notes_to_a_board_is_noted(self):
        self.settings(_boards={"board": board_block()})
        self.assertEqual(honcho.notes(), [])
        self.settings(_boards={"board": board_block(memoryFilesUploaded=None)})
        self.assertRegex(honcho.notes()[0], r"MEMORY\.md .*hosts\.board")


class RecordTests(HonchoCase):
    def setUp(self):
        super().setUp()
        self.stub = stub.Stub(0, self.shared)
        stub.configure(self.root, self.stub.url, "own")

    def save(self, card, text):
        honcho.server().save("board", {"document_id": f"kanban:ops:{card}", "content": text, "tags": []})

    def test_a_record_keeps_its_exact_text(self):
        text = "Board: ops\n\n  Card: t_1 \u00e9\n"
        self.save("t_1", text)
        self.assertEqual(self.stub.records("board"), {"kanban:ops:t_1": text})
        [conclusion] = self.stub.workspaces["board"].conclusions
        self.assertEqual((conclusion["observer_id"], conclusion["observed_id"]), ("owner", "owner"))

    def test_a_later_record_replaces_only_that_card_s(self):
        for card, text in (("t_1", "blocked"), ("t_2", "other"), ("t_1", "done")):
            self.save(card, text)
        self.assertEqual([c["content"] for c in self.stub.workspaces["board"].conclusions], ["other", "done"])

    def test_a_newer_record_of_another_process_stays(self):
        self.save("t_1", "old")
        board, server = self.stub.workspaces["board"], honcho.server()
        add = board.add_conclusions

        def add_and_be_overtaken(conclusions):
            board.add_conclusions = add
            return [*add(conclusions), *add([{**conclusions[0], "content": "newer"}])]

        board.add_conclusions = add_and_be_overtaken
        server.save("board", {"document_id": "kanban:ops:t_1", "content": "mine", "tags": []})
        self.assertEqual([c["content"] for c in board.conclusions], ["mine", "newer"])

    def test_the_old_record_stays_when_the_new_one_is_refused(self):
        self.save("t_1", "old")
        with mock.patch.object(self.stub.workspaces["board"], "add_conclusions", lambda conclusions: []), \
                self.assertRaises(api.ServerError):
            self.save("t_1", "new")
        self.assertEqual(self.stub.records("board"), {"kanban:ops:t_1": "old"})

    def test_an_old_record_that_cannot_be_deleted_is_an_error(self):
        self.save("t_1", "old")
        send = honcho._send
        with mock.patch.object(honcho, "_send", lambda server, path, payload=None, method=None:
                               None if method else send(server, path, payload)), self.assertRaises(api.ServerError):
            self.save("t_1", "new")

    def test_exists_does_not_create(self):
        self.assertIs(honcho.server().exists("board"), False)
        self.assertIs(honcho.server().exists("board"), False)
        self.save("t_1", "text")
        self.assertIs(honcho.server().exists("board"), True)


class FailureTests(HonchoCase):
    def serve(self, status, body):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def assert_fails(self, url, *calls):
        self.settings(baseUrl=url)
        for name, *args in calls:
            with self.subTest(name), self.assertRaises(api.ServerError) as caught:
                getattr(honcho.server(), name)("board", *args)
            for private in (KEY, "127.0.0.1", "private text", "server says"):
                self.assertNotIn(private, str(caught.exception))

    SAVE = ("save", {"document_id": "kanban:ops:t_1", "content": "private text", "tags": []})

    def test_server_down(self):
        self.assert_fails("http://127.0.0.1:1", self.SAVE, ("exists",))

    def test_bad_answers(self):
        for body in (b"<html>server says", b'["server says"]', b'{"server says": 1}'):
            with self.subTest(body):
                self.assert_fails(self.serve(200, body), self.SAVE, ("exists",))

    def test_a_key_that_may_not_list_workspaces_leaves_existence_open(self):
        url = self.serve(401, b'{"detail": "server says"}')
        self.assert_fails(url, self.SAVE)
        self.assertIsNone(honcho.server().exists("board"))


class SettingsTests(HonchoCase):
    def found(self, workspace="board"):
        server = honcho.server()
        used = server._api(workspace)
        return used.url.removesuffix("/v3/workspaces"), used.headers.get("Authorization"), server._peer(workspace)

    def test_records_use_the_board_s_block_and_without_one_the_profile_s(self):
        own = {"baseUrl": "http://own/v3/", "peerName": "Jo Ann"}
        self.settings(**own)
        self.assertEqual(self.found(), ("http://own", f"Bearer {KEY}", "Jo-Ann"))
        self.settings(_boards={"board": board_block(baseUrl="http://board", peerName="Al")}, **own)
        self.assertEqual(self.found(), ("http://board", f"Bearer {KEY}", "Al"))
        self.assertEqual(self.found("elsewhere")[0], "http://own")

    def test_named_profile_has_a_block_of_its_name(self):
        home = self.use_profile("al.ice")
        (home / "honcho.json").write_text(json.dumps({"hosts": {"hermes_al_ice": {"baseUrl": "http://alice"}}}))
        self.register()
        self.assertEqual(self.found()[0], "http://alice")

    def test_environment_and_defaults(self):
        os.environ["HONCHO_API_KEY"] = KEY
        self.assertEqual(self.found(), ("https://api.honcho.dev", f"Bearer {KEY}", f"uid-{os.getuid()}"))
        os.environ["HONCHO_URL"] = "http://env"
        self.assertEqual(self.found()[0], "http://env")

    def test_a_profile_that_cannot_use_honcho_saves_nothing_and_warns(self):
        for key, block in (("", {}), (KEY, {"enabled": False})):
            with self.subTest(block):
                os.environ["HONCHO_API_KEY"] = key
                self.settings(**block)
                banks._warned.clear()
                with self.assertLogs(LOGGER, "WARNING"):
                    self.assertIsNone(honcho.server())

    def test_name_problem(self):
        for name in ("ops", "Ops_1-a", "a" * 512):
            self.assertIsNone(honcho.name_problem(name))
        for name in ("", "ops memory", "ops.memory", "ops/1", "\u00e9", "ops\n", "a" * 513):
            self.assertIn("512", honcho.name_problem(name) or "", name)
        for name in ("hermes", "hermes_alice"):
            self.assertIn("profiles", honcho.name_problem(name))


if __name__ == "__main__":
    unittest.main()
