import json
import os
import unittest
from unittest import mock

from support import LOGGER, HermesCase, banks, plugin


class WorkerBankTests(HermesCase):
    def setUp(self):
        super().setUp()
        self.write_mapping({"ops": {"bank": "ops-memory"}})

    def worker(self, board):
        os.environ.update(HERMES_KANBAN_TASK="t_1", HERMES_KANBAN_BOARD=board)

    def test_mapped_board_sets_the_bank_before_any_session_starts(self):
        self.worker("ops")
        self.register()
        self.assertEqual(os.environ["HINDSIGHT_BANK_ID"], "ops-memory")

    def test_the_bank_is_logged_once_when_the_session_starts(self):
        # Hermes sets up a worker's log files only after plugins have registered.
        self.worker("ops")
        with self.assertNoLogs(LOGGER, "INFO"):
            ctx = self.register()
        with self.assertLogs(LOGGER, "INFO") as logs:
            ctx.fire("on_session_start", session_id="s1", model="m", platform="cli")
            ctx.fire("on_session_start", session_id="s2", model="m", platform="cli")
        self.assertEqual(len(logs.records), 1)
        self.assertIn("'ops'", logs.output[0])
        self.assertIn("'ops-memory'", logs.output[0])

    def test_no_bank_is_logged_when_none_was_chosen(self):
        for board in ("", "other"):
            with self.subTest(board):
                if board:
                    self.worker(board)
                with self.assertNoLogs(LOGGER, "INFO"):
                    self.register().fire("on_session_start", session_id="s1")

    def test_unmapped_board_keeps_the_profile_bank(self):
        self.worker("other")
        self.register()
        self.assertNotIn("HINDSIGHT_BANK_ID", os.environ)

    def test_default_applies_to_unmapped_board(self):
        self.write_mapping({"ops": {"bank": "ops-memory"}}, default={"bank": "fallback"})
        self.worker("other")
        self.register()
        self.assertEqual(os.environ["HINDSIGHT_BANK_ID"], "fallback")

    def test_outside_a_worker_nothing_is_set(self):
        os.environ["HERMES_KANBAN_BOARD"] = "ops"
        self.register()
        self.assertNotIn("HINDSIGHT_BANK_ID", os.environ)

    def test_process_started_by_a_worker_drops_the_inherited_bank(self):
        self.worker("ops")
        self.register()
        # Hermes strips its own HERMES_KANBAN_* pins from a gateway a worker starts, but not ours.
        del os.environ["HERMES_KANBAN_TASK"], os.environ["HERMES_KANBAN_BOARD"]
        self.register()
        self.assertNotIn("HINDSIGHT_BANK_ID", os.environ)

    def test_worker_of_an_unmapped_board_drops_an_inherited_bank(self):
        self.worker("ops")
        self.register()
        self.worker("other")
        self.register()
        self.assertNotIn("HINDSIGHT_BANK_ID", os.environ)

    def test_operator_set_bank_outside_a_worker_is_untouched(self):
        os.environ["HINDSIGHT_BANK_ID"] = "mine"
        self.register()
        self.assertEqual(os.environ["HINDSIGHT_BANK_ID"], "mine")

    def test_registered_hooks(self):
        declared = plugin.plugin.declarations()
        self.assertEqual(set(declared["provides_hooks"]),
                         {"on_session_start", "pre_llm_call", "kanban_task_completed", "kanban_task_blocked"})


class SharedMappingTests(HermesCase):
    def test_every_profile_reads_the_same_mapping(self):
        self.write_mapping({"ops": {"bank": "ops-memory"}})
        for profile in ("alice", "bob"):
            self.use_profile(profile)
            self.assertEqual(banks.load_mapping()["boards"]["ops"]["bank"], "ops-memory")

    def test_failed_write_leaves_the_old_mapping_and_no_temporary_file(self):
        banks.save_config(self.shared, {"boards": {"ops": {"bank": "first"}}})
        with mock.patch("os.replace", side_effect=OSError("disk")), self.assertRaises(OSError):
            banks.save_config(self.shared, {"boards": {"ops": {"bank": "second"}}})
        self.assertEqual(json.loads((self.shared / "config.json").read_text())["boards"]["ops"]["bank"], "first")
        self.assertEqual([p.name for p in self.shared.iterdir()], ["config.json"])

    def test_mapping_is_world_readable(self):
        path = banks.save_config(self.shared, {"boards": {}})
        self.assertEqual(path.stat().st_mode & 0o777, 0o644)

    def test_additional_banks_are_ignored_with_one_warning(self):
        self.write_mapping({"ops": {"bank": "ops-memory", "additional_banks": ["x"]}})
        with self.assertLogs(LOGGER, "WARNING") as logs:
            self.assertEqual(banks.load_mapping()["boards"]["ops"], {"bank": "ops-memory"})
            banks.load_mapping()
        self.assertEqual(len(logs.records), 1)
        self.assertIn("recall_additional_banks", logs.output[0])


if __name__ == "__main__":
    unittest.main()
