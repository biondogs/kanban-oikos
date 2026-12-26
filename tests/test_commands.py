import argparse
import contextlib
import io
import json
import os
import time
import unittest

from hermes_cli import kanban_db as kb
from hermes_cli.kanban_db_connect import connect_closing
from support import LOGGER
from test_records import RecordCase


class CommandCase(RecordCase):
    def run_cli(self, *argv):
        _, setup, handler = self.ctx.cli
        parser = argparse.ArgumentParser()
        setup(parser)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = handler(parser.parse_args(argv))
        return code, out.getvalue() + err.getvalue()

    def mapping(self):
        return json.loads((self.shared / "config.json").read_text())


class MappingCommandTests(CommandCase):
    def test_cli_set_board_writes_config(self):
        before = int(time.time())
        self.assertEqual(self.run_cli("set-board", "Free", "free-memory")[0], 0)
        entry = self.mapping()["boards"]["free"]
        self.assertEqual(entry["bank"], "free-memory")
        self.assertGreaterEqual(entry["mapped_at"], before)

    def test_repeating_a_mapping_keeps_its_time_and_a_new_bank_resets_it(self):
        self.run_cli("set-board", "ops", "ops bank/1")
        self.assertEqual(self.mapping()["boards"]["ops"]["mapped_at"], 1)
        self.run_cli("set-board", "ops", "other")
        self.assertGreater(self.mapping()["boards"]["ops"]["mapped_at"], 1)

    def test_invalid_mapping_is_never_overwritten(self):
        self.write_mapping({"ops": "wrong", "free": {"bank": "f"}})
        before = (self.shared / "config.json").read_text()
        for argv in (("set-board", "x", "y"), ("set-default", "y"), ("unset-board", "free"), ("show",), ("sync",)):
            code, text = self.run_cli(*argv)
            self.assertEqual(code, 1, argv)
            self.assertIn("'ops'", text)
        self.assertEqual((self.shared / "config.json").read_text(), before)

    def test_empty_bank_is_refused(self):
        self.assertEqual(self.run_cli("set-board", "ops", " ")[0], 1)
        self.assertEqual(self.run_cli("set-default", "")[0], 1)
        self.assertEqual(self.mapping()["boards"]["ops"]["bank"], "ops bank/1")

    def test_set_default_unset_and_show(self):
        self.assertEqual(self.run_cli("set-default", "fallback")[0], 0)
        self.assertEqual(self.run_cli("unset-board", "ops")[0], 0)
        self.assertEqual(self.run_cli("unset-board", "ops")[0], 1)
        shown = json.loads(self.run_cli("show")[1])
        self.assertEqual((shown["boards"], shown["default"]["bank"]), ({}, "fallback"))

    def test_add_recall_bank_is_gone(self):
        with self.assertRaises(SystemExit):
            self.run_cli("add-recall-bank", "ops", "x")


class CheckTests(CommandCase):
    def profile(self, name, enabled=("kanban-oikos", "hindsight"), provider="hindsight", **hindsight):
        home = self.root / "profiles" / name
        for plugin_name in ("kanban-oikos", "hindsight"):
            folder = home / "plugins" / plugin_name
            folder.mkdir(parents=True)
            (folder / "plugin.yaml").write_text(f"name: {plugin_name}\n")
        (home / "config.yaml").write_text(json.dumps({"plugins": {"enabled": list(enabled)}, "memory": {"provider": provider}}))
        (home / "hindsight").mkdir()
        (home / "hindsight" / "config.json").write_text(json.dumps(
            {"mode": "local_external", "api_url": self.server.url, "api_key": KEY_OF[name], **hindsight}))
        return home

    def test_everything_in_place(self):
        self.profile("alice")
        self.card(assignee="alice")
        code, text = self.run_cli("check")
        self.assertEqual(code, 0, text)
        self.assertIn("alice", text)

    def test_profile_without_the_plugin_is_found(self):
        self.profile("alice")
        self.profile("bob", enabled=("hindsight",))
        self.card(assignee="alice")
        self.card(assignee="bob")
        code, text = self.run_cli("check")
        self.assertEqual(code, 1)
        [line] = [line for line in text.splitlines() if "MISSING" in line]
        self.assertIn("bob", line)
        self.assertIn("kanban-oikos", line)

    def test_enabled_but_not_installed_is_found(self):
        home = self.profile("alice")
        (home / "plugins/kanban-oikos/plugin.yaml").unlink()
        self.card(assignee="alice")
        code, text = self.run_cli("check")
        self.assertEqual(code, 1)
        self.assertIn("not installed", text)

    def lines_about(self, name, text):
        return [line.split()[0] for line in text.splitlines() if name in line]

    def test_assignee_that_is_not_a_profile_is_a_note(self):
        self.card(assignee="ghost")
        self.card(assignee="Not a profile!")
        code, text = self.run_cli("check")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.lines_about("ghost", text), ["note"])
        self.assertEqual(self.lines_about("not a profile!", text.lower()), ["note"])

    def test_other_memory_provider_is_a_note_and_its_cards_are_saved(self):
        home = self.profile("alice", provider="honcho", bank_id_template="{profile}")
        (home / "plugins/hindsight/plugin.yaml").unlink()
        task_id = self.card(assignee="alice")
        code, text = self.run_cli("check")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.lines_about("alice", text), ["note", "ok"])
        self.use_profile("alice")
        self.complete(task_id)
        self.assertEqual([c["bank"] for c in self.server.saves()], ["ops bank/1"])

    def test_other_memory_provider_without_hindsight_settings_cannot_save_cards(self):
        home = self.profile("alice", provider="honcho")
        (home / "hindsight/config.json").unlink()
        task_id = self.card(assignee="alice")
        code, text = self.run_cli("check")
        self.assertEqual(code, 1)
        self.assertEqual(self.lines_about("alice", text), ["note", "MISSING"])
        self.use_profile("alice")
        self.complete(task_id)
        self.assertEqual(self.server.saves(), [])

    def test_profiles_of_old_cards_are_not_listed(self):
        self.profile("alice")
        task_id = self.card(assignee="ghost")
        with connect_closing(board="ops") as conn, kb.write_txn(conn):
            conn.execute("UPDATE tasks SET created_at = 1000 WHERE id = ?", (task_id,))
        code, text = self.run_cli("check")
        self.assertEqual(code, 0, text)
        self.assertNotIn("ghost", text)

    def test_missing_bank_and_missing_board_are_found(self):
        self.write_mapping({"ops": {"bank": "nowhere", "mapped_at": 1}, "typo": {"bank": "ops bank/1", "mapped_at": 1}})
        code, text = self.run_cli("check")
        self.assertEqual(code, 1)
        self.assertEqual(len([line for line in text.splitlines() if "MISSING" in line]), 2, text)

    def test_bank_that_cannot_be_checked_fails(self):
        self.server.mode = "error"
        code, text = self.run_cli("check")
        self.assertEqual(code, 1)
        self.assertIn("HTTP 500", text)

    def test_settings_that_beat_the_board_bank_are_noted(self):
        self.profile("alice", bank_id_template="{profile}")
        self.card(assignee="alice")
        self.assertIn("bank_id_template", self.run_cli("check")[1])

    def test_output_holds_no_key(self):
        self.profile("alice")
        self.card(assignee="alice")
        self.assertNotIn(KEY_OF["alice"], self.run_cli("check")[1])


KEY_OF = {"alice": "alice-private-key", "bob": "bob-private-key"}


class ToolTests(CommandCase):
    def status(self):
        return json.loads(self.ctx.tools["kanban_memory_bank"]({}))

    def test_shows_mapping_receipts_and_profile_bank(self):
        self.configure(mode="local_external", api_url=self.server.url, api_key="private", bank_id="mine")
        ids = [self.card() for _ in range(6)]
        for task_id in ids:
            self.complete(task_id)
        out = self.status()
        self.assertTrue(out["enabled"])
        self.assertEqual(out["boards"]["ops"]["bank"], "ops bank/1")
        self.assertEqual(out["session_bank"], "mine")
        self.assertEqual([r["task_id"] for r in out["last_saved"]], ids[:0:-1])
        self.assertNotIn("private", json.dumps(out))

    def test_shows_the_board_bank_in_a_worker(self):
        os.environ.update(HERMES_KANBAN_TASK="t_1", HERMES_KANBAN_BOARD="ops")
        self.ctx = self.register()
        self.assertEqual(self.status()["session_bank"], "ops bank/1")


if __name__ == "__main__":
    unittest.main()
