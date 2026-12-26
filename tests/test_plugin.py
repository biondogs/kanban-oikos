import json
import os
import unittest

from support import HermesCase, banks


class ResolutionTests(unittest.TestCase):
    def test_known_board_resolves_own_bank(self):
        cfg = {"boards": {"ops": {"bank": "ops-memory"}}, "default": {"bank": "d"}}
        self.assertEqual(banks.resolve_bank(cfg, "ops"), {"bank": "ops-memory"})

    def test_unknown_board_falls_back_to_default(self):
        cfg = {"boards": {"ops": {"bank": "ops-memory"}}, "default": {"bank": "d"}}
        self.assertEqual(banks.resolve_bank(cfg, "nope"), {"bank": "d"})

    def test_disabled_config_resolves_none(self):
        self.assertIsNone(banks.resolve_bank(None, "ops"))
        self.assertIsNone(banks.resolve_bank({}, "ops"))


class LoadValidationTests(HermesCase):
    def setUp(self):
        super().setUp()
        self.shared.mkdir(parents=True)

    def test_non_mapping_board_entry_rejects_whole_config(self):
        self.write_mapping({"ops": "wrong"}, default={"bank": "D"})
        self.assertIsNone(banks.load_config(self.shared))

    def test_invalid_default_rejects_whole_config(self):
        self.write_mapping({"ops": {"bank": "O"}}, default=42)
        self.assertIsNone(banks.load_config(self.shared))

    def test_parser_value_error_disables_without_crash(self):
        (self.shared / "config.json").write_bytes(b'{"boards":{},"default":' + b"1" * 5000 + b"}")
        self.assertIsNone(banks.load_config(self.shared))

    def test_invalid_utf8_disables_without_crash(self):
        (self.shared / "config.json").write_bytes(b"\xff\xfe boards")
        self.assertIsNone(banks.load_config(self.shared))


class PluginBehaviorTests(HermesCase):
    def setUp(self):
        super().setUp()
        self.shared.mkdir(parents=True)
        os.environ.update(HERMES_KANBAN_TASK="t_1", HERMES_KANBAN_BOARD="ops")

    def assert_disabled_but_loaded(self):
        ctx = self.register()
        self.assertNotIn("HINDSIGHT_BANK_ID", os.environ)
        self.assertEqual(len(ctx.hooks), 3)
        self.assertFalse(json.loads(ctx.tools["kanban_memory_bank"]({}))["enabled"])

    def test_malformed_config_warns_and_registers_without_crash(self):
        (self.shared / "config.json").write_text("{not json")
        with self.assertLogs("kanban_oikos", "WARNING") as logs:
            self.assert_disabled_but_loaded()
        self.assertEqual(len(logs.records), 1)

    def test_malformed_board_settings_choose_no_bank(self):
        self.write_mapping({"ops": {"bank": "good"}, "bad": "wrong"}, default={"bank": "D"})
        self.assert_disabled_but_loaded()

    def test_parser_value_error_keeps_hooks_and_tool(self):
        (self.shared / "config.json").write_bytes(b'{"boards":{},"default":' + b"1" * 5000 + b"}")
        self.assert_disabled_but_loaded()

    def test_status_reports_enabled_and_default(self):
        self.write_mapping({"a": {"bank": "a"}}, default={"bank": "d"})
        out = json.loads(self.register().tools["kanban_memory_bank"]({}))
        self.assertTrue(out["enabled"])
        self.assertEqual(out["default"], {"bank": "d"})

    def test_status_survives_corrupt_receipt(self):
        self.write_mapping({"a": {"bank": "a"}})
        (self.shared / "receipts" / "a").mkdir(parents=True)
        (self.shared / "receipts" / "a" / "bad.json").write_bytes(b"\xff")
        self.assertEqual(json.loads(self.register().tools["kanban_memory_bank"]({}))["last_saved"], [])


if __name__ == "__main__":
    unittest.main()
