import importlib.util
import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from support import LOGGER, ROOT, HermesCase, api, banks, systems

honcho = importlib.import_module("kanban_oikos.systems.honcho")
# Not by its own name, which is also that of the package the real plugin imports.
_spec = importlib.util.spec_from_file_location("honcho_stub", ROOT / "test" / "e2e" / "stubs" / "honcho.py")
stub = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(stub)
KEY = stub.KEY

# The parts of the real plugin that ours touches, resolving settings in the real one's order.
CLIENT = '''
import json
from dataclasses import dataclass, field
from agent.secret_scope import get_secret
from hermes_constants import get_hermes_home

@dataclass
class HonchoClientConfig:
    host: str = "hermes"
    workspace_id: str = "hermes"
    api_key: str | None = None
    base_url: str | None = None
    environment: str = "production"
    peer_name: str | None = None
    ai_peer: str = "hermes"
    enabled: bool = False
    raw: dict = field(default_factory=dict)

    def bound_config_path(self):
        return get_hermes_home() / "honcho.json"

    @classmethod
    def from_env(cls, workspace_id="hermes", host=None):
        key, url = get_secret("HONCHO_API_KEY"), get_secret("HONCHO_BASE_URL")
        return cls(workspace_id=workspace_id, api_key=key, base_url=url, enabled=bool(key or url),
                   environment=get_secret("HONCHO_ENVIRONMENT") or "production")

    @classmethod
    def from_global_config(cls, host=None, config_path=None):
        host = host or get_secret("HERMES_HONCHO_HOST") or "hermes"
        path = get_hermes_home() / "honcho.json"
        if not path.exists():
            return cls.from_env(host=host)
        file = json.loads(path.read_text())
        block = file.get("hosts", {}).get(host) or {k: v for k, v in file.items() if k != "hosts"}
        key, url = block.get("apiKey") or get_secret("HONCHO_API_KEY"), block.get("baseUrl")
        return cls(host, block.get("workspace") or host, key, url, peer_name=block.get("peerName"),
                   enabled=block.get("enabled", bool(key or url)), raw={"hosts": {host: block}})
'''
OAUTH = '''
def ensure_fresh_token(path, host):
    fresh = path.with_name("fresh-token")
    return (fresh.read_text(), True) if fresh.exists() else (None, False)
'''


class HonchoCase(HermesCase):
    def setUp(self):
        super().setUp()
        for name in [n for n in os.environ if n.startswith("HONCHO_")]:
            del os.environ[name]
        self.use_provider("honcho")
        self.plugin = self.root / "plugins" / "honcho"
        self.plugin.mkdir(parents=True)
        (self.plugin / "__init__.py").write_text("# register_memory_provider\n")
        (self.plugin / "client.py").write_text(CLIENT)
        (self.plugin / "oauth.py").write_text(OAUTH)

    def settings(self, **block):
        (self.root / "honcho.json").write_text(json.dumps({"hosts": {"hermes": block}}))

    def config(self):
        """What the provider gets when its session starts."""
        from plugins.memory import import_provider_module

        return import_provider_module("honcho", "client").HonchoClientConfig.from_global_config()


class PinTests(HonchoCase):
    def test_the_pin_wins_over_every_setting(self):
        file = {"apiKey": KEY, "baseUrl": "http://own", "peerName": "jo", "workspace": "own"}
        styles = {
            "host block": ({"hosts": {"hermes": file}}, {}),
            "top level": (file, {}),
            "another host": ({"hosts": {"hermes": file, "work": file}}, {"HERMES_HONCHO_HOST": "work"}),
            "environment": (None, {"HONCHO_API_KEY": KEY, "HONCHO_BASE_URL": "http://own"}),
        }
        for style, (settings, env) in styles.items():
            with self.subTest(style), mock.patch.dict(os.environ, env):
                (self.root / "honcho.json").unlink(missing_ok=True)
                if settings:
                    (self.root / "honcho.json").write_text(json.dumps(settings))
                before = self.config()
                honcho.pin(f"board-{len(style)}")
                pinned = self.config()
                self.assertEqual(pinned.workspace_id, f"board-{len(style)}")
                self.assertEqual(type(pinned).from_env().workspace_id, f"board-{len(style)}")
                self.assertEqual((pinned.api_key, pinned.base_url, pinned.peer_name, pinned.host),
                                 (before.api_key, before.base_url, before.peer_name, before.host))

    def test_the_profile_s_private_notes_are_not_uploaded_to_a_board(self):
        self.settings(apiKey=KEY)
        honcho.pin("board")
        self.assertTrue(self.config().raw["hosts"]["hermes"]["memoryFilesUploaded"])
        self.assertNotIn("memoryFilesUploaded", (self.root / "honcho.json").read_text())

    def test_a_plugin_that_changed_is_refused_and_left_alone(self):
        for old, new in (("class HonchoClientConfig", "class Renamed"), ("def from_env", "def renamed"),
                         ("workspace_id", "renamed"), ("raw", "renamed")):
            with self.subTest(old):
                (self.plugin / "client.py").write_text(CLIENT.replace(old, new))
                self.reload()
                with self.assertRaises(systems.PinError):
                    honcho.pin("board")

    def test_a_missing_plugin_is_refused(self):
        (self.plugin / "__init__.py").unlink()
        with self.assertRaises(systems.PinError):
            honcho.pin("board")

    def reload(self):
        for name in [n for n in sys.modules if n.startswith("_hermes_user_memory.honcho")]:
            del sys.modules[name]

    def test_only_a_worker_is_pinned(self):
        self.settings(apiKey=KEY, workspace="own")
        self.write_mapping({"ops": {"bank": "board"}})
        os.environ["HERMES_KANBAN_BOARD"] = "ops"
        with mock.patch.object(systems, "NAMES", ("hindsight", "honcho")):
            self.register()
            self.assertEqual((self.config().workspace_id, honcho.session_space()), ("own", "own"))
            os.environ["HERMES_KANBAN_TASK"] = "t_1"
            self.register()
            self.assertEqual((self.config().workspace_id, honcho.session_space()), ("board", "board"))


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
        send = honcho.Honcho._send
        with mock.patch.object(honcho.Honcho, "_send", lambda server, path, payload=None, method=None:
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
        self.settings(apiKey=KEY, baseUrl=url)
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
    def found(self):
        server = honcho.server()
        return server.api.url.removesuffix("/v3/workspaces"), server.api.headers.get("Authorization"), server.peer

    def test_the_plugin_s_own_settings_are_used(self):
        self.settings(apiKey=KEY, baseUrl="http://own/v3/", peerName="Jo Ann")
        self.assertEqual(self.found(), ("http://own", f"Bearer {KEY}", "Jo-Ann"))

    def test_the_url_falls_back_as_in_the_plugin(self):
        self.settings(apiKey=KEY)
        self.assertEqual(self.found()[0], "https://api.honcho.dev")
        (self.root / "config.yaml").write_text(json.dumps({"honcho": {"base_url": "http://yaml"}}))
        self.assertEqual(self.found()[0], "http://yaml")

    def test_a_local_environment_is_not_sent_to_the_cloud(self):
        os.environ.update(HONCHO_API_KEY=KEY, HONCHO_ENVIRONMENT="local")
        self.assertEqual(self.found()[0], "http://localhost:8000")

    def test_a_server_without_a_key_and_a_user_without_a_name(self):
        self.settings(baseUrl="http://own")
        self.assertEqual(self.found(), ("http://own", None, f"uid-{os.getuid()}"))

    def test_a_signed_in_profile_uses_a_fresh_token(self):
        self.settings(apiKey="expired")
        (self.root / "fresh-token").write_text("fresh")
        self.assertEqual(self.found()[1], "Bearer fresh")

    def test_a_profile_that_cannot_use_honcho_saves_nothing_and_is_noted(self):
        for block in ({}, {"apiKey": KEY, "enabled": False}):
            with self.subTest(block):
                self.settings(**block)
                banks._warned.clear()
                with self.assertLogs(LOGGER, "WARNING"):
                    self.assertIsNone(honcho.server())
                self.assertEqual(len(honcho.notes()), 1)
        self.settings(apiKey=KEY)
        self.assertEqual(honcho.notes(), [])

    def test_name_problem(self):
        for name in ("ops", "Ops_1-a", "a" * 512):
            self.assertIsNone(honcho.name_problem(name))
        for name in ("", "ops memory", "ops.memory", "ops/1", "\u00e9", "ops\n", "a" * 513):
            self.assertIn("512", honcho.name_problem(name) or "", name)


if __name__ == "__main__":
    unittest.main()
