import json
import os
import sqlite3
import unittest
from contextlib import closing
from importlib import import_module
from unittest import mock

from support import LOGGER, HermesCase, api, systems

holographic = import_module("kanban_oikos.systems.holographic")

# The parts of the real plugin that this system touches.
PROVIDER = '''
from agent.memory_provider import MemoryProvider
from hermes_cli.config import cfg_get, load_config_readonly


class HolographicMemoryProvider(MemoryProvider):
    name = "holographic"

    def __init__(self):
        self._config = cfg_get(load_config_readonly(), "plugins", "hermes-memory-store", default=None) or {}
        self._hrr_dim = int(self._config.get("hrr_dim", 1024))
        self.opened = None

    def is_available(self):
        return True

    def get_tool_schemas(self):
        return []

    def initialize(self, session_id, **kwargs):
        path = self._config.get("db_path", "$HERMES_HOME/memory_store.db")
        self.opened = path.replace("$HERMES_HOME", kwargs["hermes_home"])
        self.started = (session_id, kwargs, {k: v for k, v in self._config.items() if k != "db_path"})


def register(ctx):
    ctx.register_memory_provider(HolographicMemoryProvider())
'''
STORE = '''
import contextlib
import sqlite3


class MemoryStore:
    def __init__(self, db_path, default_trust=0.5, hrr_dim=1024):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(db_path, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("CREATE TABLE IF NOT EXISTS facts (fact_id INTEGER PRIMARY KEY, content UNIQUE, tags, hrr_dim)")
        self.hrr_dim = hrr_dim

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.conn.close()

    @contextlib.contextmanager
    def _tx(self):
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            yield

    def read(self, sql, params=()):
        return self.conn.execute(sql, params).fetchall()

    def add_fact_status(self, content, category="general", tags=""):
        if rows := self.read("SELECT fact_id FROM facts WHERE content = ?", (content,)):
            return rows[0]["fact_id"], False
        sql = "INSERT INTO facts (content, tags, hrr_dim) VALUES (?, ?, ?)"
        return self.conn.execute(sql, (content, tags, self.hrr_dim)).lastrowid, True

    def update_fact(self, fact_id, content=None):
        if self.read("SELECT 1 FROM facts WHERE content = ? AND fact_id != ?", (content, fact_id)):
            raise ValueError("duplicate: " + content)
        return self.conn.execute("UPDATE facts SET content = ? WHERE fact_id = ?", (content, fact_id)).rowcount == 1
'''


class HolographicCase(HermesCase):
    def setUp(self):
        super().setUp()
        for patch in (mock.patch.object(systems, "NAMES", ("hindsight", "holographic")),
                      mock.patch.object(holographic, "_pinned_space", "")):
            patch.start()
            self.addCleanup(patch.stop)
        self.install()
        self.configure()
        self.write_mapping({"ops": {"bank": "ops bank/1"}})
        self.file = self.shared / "holographic" / "ops%20bank%2F1" / "memory_store.db"

    def install(self, provider=PROVIDER, home=None):
        folder = (home or self.root) / "plugins" / "holographic"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "__init__.py").write_text(provider)
        (folder / "store.py").write_text(STORE)

    def configure(self, **settings):
        config = {"memory": {"provider": "holographic"}, "plugins": {"hermes-memory-store": settings}}
        (self.root / "config.yaml").write_text(json.dumps(config))

    def session(self):
        """The provider as Hermes loads and starts it."""
        from plugins.memory import load_memory_provider

        provider = load_memory_provider("holographic")
        provider.initialize("s1", hermes_home=str(self.root), platform="cli")
        return provider


class PinTests(HolographicCase):
    def worker(self):
        os.environ.update(HERMES_KANBAN_TASK="t_1", HERMES_KANBAN_BOARD="ops")
        self.register()

    def test_the_boards_file_wins_over_every_configured_path(self):
        self.worker()
        for settings in ({}, {"db_path": "/elsewhere/own.db"}, {"db_path": "$HERMES_HOME/own.db"}):
            with self.subTest(settings):
                self.configure(**settings)
                self.assertEqual(self.session().opened, str(self.file))

    def test_the_rest_of_the_session_is_as_configured(self):
        self.configure(db_path="/elsewhere/own.db", auto_extract="true")
        self.worker()
        self.assertEqual(self.session().started,
                         ("s1", {"hermes_home": str(self.root), "platform": "cli"}, {"auto_extract": "true"}))

    def test_a_later_pin_replaces_the_first(self):
        holographic.pin("first")
        holographic.pin("ops bank/1")
        self.assertEqual(self.session().opened, str(self.file))

    def test_a_chat_keeps_its_own_file(self):
        self.configure(db_path="$HERMES_HOME/own.db")
        self.register()
        self.assertEqual(self.session().opened, str(self.root / "own.db"))
        self.assertEqual(holographic.session_space(), "$HERMES_HOME/own.db")

    def test_a_worker_reports_the_boards_space(self):
        self.worker()
        self.assertEqual(holographic.session_space(), "ops bank/1")

    def test_another_scope_is_refused_and_noted(self):
        for scope in ("user", "Chat", "thread", "users"):
            with self.subTest(scope):
                self.configure(scope=scope)
                self.assertIn("scope", holographic.notes()[0])
                with self.assertRaisesRegex(systems.PinError, "scope"):
                    holographic.pin("ops bank/1")
        for scope in ("", None, " Profile "):
            self.configure(scope=scope)
            self.assertEqual(holographic.notes(), [])

    def test_a_plugin_that_works_differently_is_refused(self):
        for profile, old, new in (("alice", "self._config", "self._settings"), ("bob", "class Holographic", "class Other")):
            with self.subTest(new):
                self.install(PROVIDER.replace(old, new), self.use_profile(profile))
                with self.assertRaises(systems.PinError):
                    holographic.pin("ops bank/1")

    def test_a_missing_plugin_is_refused(self):
        self.use_profile("bare")
        with self.assertRaises(systems.PinError):
            holographic.pin("ops bank/1")


class SaveTests(HolographicCase):
    def save(self, card, text):
        holographic.server().save("ops bank/1", {"document_id": f"kanban:ops:{card}", "content": text, "tags": ["kanban"]})

    def sql(self, statement):
        with closing(sqlite3.connect(self.file, isolation_level=None)) as conn:
            return conn.execute(statement).fetchall()

    def rows(self, columns="tags, content"):
        return self.sql(f"SELECT {columns} FROM facts ORDER BY fact_id")

    def test_a_record_replaces_the_cards_earlier_one_and_no_other(self):
        self.save("t_1", "Card: t_1\n\nReason:\nCafé  ✓")
        self.save("t_2", "Card: t_2")
        self.save("t_1", "Card: t_1\n\nSummary:\nDone  ✓")
        self.save("t_1", "Card: t_1\n\nSummary:\nDone  ✓")
        self.assertEqual(self.rows(), [("kanban:ops:t_1", "Card: t_1\n\nSummary:\nDone  ✓"), ("kanban:ops:t_2", "Card: t_2")])

    def test_every_profile_writes_the_same_file_with_its_own_vector_size(self):
        self.save("t_1", "one")
        self.root = self.use_profile("alice")
        self.install()
        self.configure(hrr_dim="512")
        self.save("t_2", "two")
        self.assertEqual(self.rows("tags, hrr_dim"), [("kanban:ops:t_1", 1024), ("kanban:ops:t_2", 512)])

    def test_a_text_that_another_fact_has_is_an_error(self):
        self.save("t_1", "private text")
        with self.assertRaises(api.ServerError):
            self.save("t_2", "private text")
        self.save("t_2", "other")
        with self.assertRaises(api.ServerError) as caught:
            self.save("t_2", "private text")
        self.assertNotIn("private", str(caught.exception))
        self.assertEqual([text for _, text in self.rows()], ["private text", "other"])

    def test_two_facts_with_the_cards_tag_are_left_alone(self):
        self.save("t_1", "one")
        self.sql("INSERT INTO facts (content, tags) VALUES ('two', 'kanban:ops:t_1')")
        with self.assertRaises(api.ServerError):
            self.save("t_1", "three")
        self.assertEqual([text for _, text in self.rows()], ["one", "two"])

    def test_an_unusable_file_is_an_error_without_its_path(self):
        self.file.mkdir(parents=True)
        with self.assertRaises(api.ServerError) as caught:
            self.save("t_1", "private text")
        self.assertEqual(str(caught.exception), "OperationalError")

    def test_only_an_existing_file_is_known(self):
        self.assertIsNone(holographic.server().exists("ops bank/1"))
        self.assertFalse(self.file.exists())
        self.save("t_1", "one")
        self.assertIs(holographic.server().exists("ops bank/1"), True)

    def test_a_profile_without_the_plugin_saves_nothing_and_warns_once(self):
        self.use_profile("bare")
        with self.assertLogs(LOGGER, "WARNING") as logs:
            self.assertIsNone(holographic.server())
            self.assertIsNone(holographic.server())
        self.assertEqual(len(logs.records), 1)


class NameTests(unittest.TestCase):
    def test_a_name_must_work_as_a_folder(self):
        for name in (".", "..", "x" * 256, "é" * 43):
            self.assertIsNotNone(holographic.name_problem(name), name)
        for name in ("ops bank/1", "../up", "x" * 255, "é" * 42):
            self.assertIsNone(holographic.name_problem(name), name)


if __name__ == "__main__":
    unittest.main()
