import json
import logging
import os
import threading
import time
import unittest
from unittest import mock

from hermes_cli import kanban_db as kb
from hermes_cli.kanban_db_boards import create_board
from hermes_cli.kanban_db_connect import connect_closing
from support import EVENTS, LOGGER, HermesCase, StubServer, api, hermes_host, hindsight

KEY = "hsk-very-private-key"
SECRET = "ghp_" + "a1B2" * 9


class RecordCase(HermesCase):
    def setUp(self):
        super().setUp()
        self.server = StubServer(banks=["ops bank/1"])
        thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.release.set)
        os.environ["HINDSIGHT_API_KEY"] = KEY
        self.configure(mode="local_external", api_url=self.server.url)
        create_board("ops")
        create_board("free")
        self.write_mapping({"ops": {"bank": "ops bank/1", "mapped_at": 1}})
        self.ctx = self.register()
        kb._fire_kanban_lifecycle_hook, original = self.fire, kb._fire_kanban_lifecycle_hook
        self.addCleanup(setattr, kb, "_fire_kanban_lifecycle_hook", original)
        self.deliver = True

    def fire(self, event, task_id, **fields):
        """Hermes' own call site and payload, delivered to the hooks this plugin registered."""
        if self.deliver and event in EVENTS:
            self.ctx.fire(event, task_id=task_id, telemetry_schema_version=1, **fields)

    def configure(self, **config):
        path = self.root / "hindsight" / "config.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(config))

    def card(self, board="ops", title="Fix the pump", body="It leaks.", assignee="alice"):
        with connect_closing(board=board) as conn:
            return kb.create_task(conn, title=title, body=body, assignee=assignee)

    def complete(self, task_id, summary="Replaced the seal.", board="ops"):
        with kb.scoped_current_board(board), connect_closing(board=board) as conn:
            self.assertTrue(kb.complete_task(conn, task_id, summary=summary))

    def block(self, task_id, reason="Need a part.", board="ops"):
        with kb.scoped_current_board(board), connect_closing(board=board) as conn:
            self.assertTrue(kb.block_task(conn, task_id, reason=reason))

    def missed(self, board="ops", finished_ago=3600, **kwargs):
        """A card closed by a profile without the plugin."""
        task_id = self.card(board=board, **kwargs)
        self.deliver = False
        self.complete(task_id, board=board)
        self.deliver = True
        when = int(time.time()) - finished_ago
        with connect_closing(board=board) as conn, kb.write_txn(conn):
            conn.execute("UPDATE tasks SET completed_at = ? WHERE id = ?", (when, task_id))
        return task_id

    def receipts(self):
        return [json.loads(p.read_text()) for p in sorted(self.shared.glob("receipts/*/*.json"))]

    def status(self, task_id, board="ops"):
        with connect_closing(board=board) as conn:
            return kb.get_task(conn, task_id).status

    def saved_ids(self):
        return [c["body"]["items"][0]["document_id"].rsplit(":", 1)[1] for c in self.server.saves()]


class RecordTests(RecordCase):
    def test_completed_card_is_saved_to_the_board_bank(self):
        task_id = self.card()
        self.complete(task_id)
        [call] = self.server.saves()
        self.assertEqual(call["raw_bank"], "ops%20bank%2F1")
        self.assertEqual(call["auth"], f"Bearer {KEY}")
        self.assertEqual(call["body"], {"async": True, "items": [{
            "content": (f"Board: ops\nCard: {task_id}\nOutcome: completed\nTitle: Fix the pump\nAgent: alice\n\n"
                        "Summary:\nReplaced the seal.\n\nCard text:\nIt leaks."),
            "document_id": f"kanban:ops:{task_id}",
            "tags": ["agent:alice", "board:ops", "kanban"],
        }]})

    def test_blocked_then_completed_card_keeps_one_document(self):
        task_id = self.card()
        self.block(task_id)
        self.assertIn("Outcome: blocked", self.server.saves()[0]["body"]["items"][0]["content"])
        self.assertIn("Reason:\nNeed a part.", self.server.saves()[0]["body"]["items"][0]["content"])
        with connect_closing(board="ops") as conn:
            kb.unblock_task(conn, task_id)
        self.complete(task_id)
        self.assertEqual({c["body"]["items"][0]["document_id"] for c in self.server.saves()}, {f"kanban:ops:{task_id}"})
        [receipt] = self.receipts()
        self.assertEqual((receipt["board"], receipt["task_id"], receipt["outcome"]), ("ops", task_id, "completed"))
        self.assertIsInstance(receipt["run_id"], int)

    def test_long_text_is_cut(self):
        self.complete(self.card(body="b" * 5000), summary="s" * 9000)
        content = self.server.saves()[0]["body"]["items"][0]["content"]
        self.assertEqual((content.count("b" * 2000), content.count("b" * 2001)), (1, 0))
        self.assertEqual((content.count("s" * 6000), content.count("s" * 6001)), (1, 0))

    def test_secrets_are_redacted_even_across_the_cut(self):
        self.complete(self.card(title=f"use {SECRET}", body="x " * 990 + SECRET), summary=f"token {SECRET}")
        sent = json.dumps(self.server.saves()[0]["body"])
        self.assertNotIn(SECRET[:16], sent)

    def test_unmapped_board_is_not_saved_unless_there_is_a_default(self):
        self.complete(self.card(board="free"), board="free")
        self.assertEqual(self.server.saves(), [])
        self.write_mapping({}, default={"bank": "fallback"})
        self.complete(self.card(board="free"), board="free")
        self.assertEqual([c["bank"] for c in self.server.saves()], ["fallback"])

    def test_mapping_change_applies_to_the_next_card(self):
        self.write_mapping({"ops": {"bank": "moved"}})
        self.complete(self.card())
        self.assertEqual(self.server.saves()[0]["bank"], "moved")


class ReportedBoardTests(RecordCase):
    """A chat's kanban_complete(board=...) closes the card there, but Hermes reports the current board."""

    def close_from_a_chat_on(self, current):
        task_id = self.card()
        with kb.scoped_current_board(current), connect_closing(board="ops") as conn:
            self.assertTrue(kb.complete_task(conn, task_id, summary="Replaced the seal."))
        return task_id

    def test_card_is_saved_to_the_board_that_holds_it(self):
        task_id = self.close_from_a_chat_on("free")
        [call] = self.server.saves()
        self.assertEqual(call["bank"], "ops bank/1")
        self.assertEqual(call["body"]["items"][0]["document_id"], f"kanban:ops:{task_id}")

    def test_also_when_the_reported_board_is_mapped(self):
        self.write_mapping({b: {"bank": b, "mapped_at": 1} for b in ("ops", "free")})
        self.close_from_a_chat_on("free")
        self.assertEqual([c["bank"] for c in self.server.saves()], ["ops"])

    def test_blocked_card_is_saved_to_the_board_that_holds_it(self):
        task_id = self.card()
        with kb.scoped_current_board("free"), connect_closing(board="ops") as conn:
            self.assertTrue(kb.block_task(conn, task_id, reason="Need a part."))
        [call] = self.server.saves()
        self.assertEqual(call["bank"], "ops bank/1")
        self.assertEqual(call["body"]["items"][0]["document_id"], f"kanban:ops:{task_id}")

    def test_card_on_no_board_warns(self):
        with self.assertLogs(LOGGER, "WARNING") as logs:
            self.ctx.fire("kanban_task_completed", board="ops", task_id="t_gone", run_id=1, summary="private")
        self.assertEqual(len(logs.records), 1)
        self.assertIn("t_gone", logs.output[0])


class ConnectionTests(RecordCase):
    def test_url_and_key_fall_back_to_the_environment(self):
        self.configure(mode="local_external")
        os.environ.update(HINDSIGHT_API_URL=self.server.url, HINDSIGHT_API_KEY="from-env")
        self.complete(self.card())
        self.assertEqual(self.server.saves()[0]["auth"], "Bearer from-env")

    def test_a_key_in_hindsight_s_file_is_not_used(self):
        for name in ("api_key", "apiKey"):
            self.configure(mode="local_external", api_url=self.server.url, **{name: "from-file"})
            self.complete(self.card())
        self.assertEqual([c["auth"] for c in self.server.saves()], [f"Bearer {KEY}"] * 2)

    def test_cloud_without_a_key_sends_nothing(self):
        del os.environ["HINDSIGHT_API_KEY"]
        self.configure(mode="cloud", api_url=self.server.url, api_key="from-file")
        with self.assertLogs(LOGGER, "WARNING"):
            self.complete(self.card())
        self.assertEqual(self.server.saves(), [])

    def test_embedded_mode_warns_once_and_sends_nothing(self):
        self.configure(mode="local_embedded", api_url=self.server.url)
        with self.assertLogs(LOGGER, "WARNING") as logs:
            self.complete(self.card())
            self.complete(self.card())
        self.assertEqual(len(logs.records), 1)
        self.assertEqual(self.server.saves(), [])


class FailureTests(RecordCase):
    def assert_card_unaffected(self):
        task_id = self.card(title="private title")
        with self.assertLogs(level="DEBUG") as logs:
            logging.getLogger(LOGGER).debug("capture started")
            self.complete(task_id, summary="private summary")
        self.assertEqual(self.status(task_id), "done")
        self.assertEqual(self.receipts(), [])
        warnings = [r for r in logs.records if r.name.startswith(LOGGER) and r.levelno >= logging.WARNING]
        self.assertEqual(len(warnings), 1, logs.output)
        text = "\n".join(logs.output)
        for private in (KEY, "private title", "private summary", "It leaks."):
            self.assertNotIn(private, text)

    def test_unexpected_error(self):
        with mock.patch.object(hindsight.Hindsight, "save", side_effect=RuntimeError("private summary")):
            self.assert_card_unaffected()

    def test_server_down(self):
        self.configure(mode="local_external", api_url="http://127.0.0.1:1")
        self.assert_card_unaffected()

    def test_timeout(self):
        self.server.mode = "hang"
        with mock.patch.object(api, "TIMEOUT", 0.2):
            self.assert_card_unaffected()

    def test_timeout_covers_an_answer_that_trickles_in(self):
        self.server.mode = "trickle"
        with mock.patch.object(api, "TIMEOUT", 0.2):
            self.assert_card_unaffected()
        self.assertTrue(self.server.abandoned.wait(5), "the client waited for the whole answer")

    def test_error_answers(self):
        for mode in ("unauthorized", "error", "rejected", "bad_json", "refused"):
            with self.subTest(mode):
                self.server.mode = mode
                self.assert_card_unaffected()

    def test_redirect_is_not_followed_with_the_key(self):
        self.server.mode = "redirect"
        self.assert_card_unaffected()

    def test_unusable_url(self):
        self.configure(mode="local_external", api_url="file:///etc/passwd")
        self.assert_card_unaffected()

    def test_receipt_that_cannot_be_written(self):
        (self.shared / "receipts").write_text("in the way")
        self.assert_card_unaffected()

    def test_success_logs_no_key_or_record_text(self):
        with self.assertLogs(level="DEBUG") as logs:
            logging.getLogger(LOGGER).debug("capture started")
            self.complete(self.card(title="private title"), summary="private summary")
        self.assertEqual(len(self.server.saves()), 1)
        for private in (KEY, "private title", "private summary", "It leaks."):
            self.assertNotIn(private, "\n".join(logs.output))


class CatchUpTests(RecordCase):
    def test_a_save_also_sends_up_to_three_missed_cards_of_that_board(self):
        missed = [self.missed(finished_ago=9000 - i) for i in range(4)]
        self.missed(board="free")
        current = self.card()
        self.complete(current)
        self.assertEqual(self.saved_ids(), [current, *missed[:3]])

    def test_a_failed_save_retries_nothing(self):
        self.missed()
        self.server.mode = "error"
        with self.assertLogs(LOGGER, "WARNING"):
            self.complete(self.card())
        self.assertEqual(len(self.server.saves()), 1)

    def test_a_card_another_process_is_saving_right_now_is_left_alone(self):
        self.missed(finished_ago=0)
        current = self.card()
        self.complete(current)
        self.assertEqual(self.saved_ids(), [current])


    def test_a_card_completed_during_the_catch_up_is_not_set_back_to_blocked(self):
        first = self.missed(finished_ago=9000)
        blocked = self.card()
        self.deliver = False
        self.block(blocked)
        self.deliver = True
        with connect_closing(board="ops") as conn, kb.write_txn(conn):
            conn.execute("UPDATE task_events SET created_at = created_at - 3600 WHERE task_id = ?", (blocked,))
            conn.execute("UPDATE task_runs SET ended_at = ended_at - 3600 WHERE task_id = ?", (blocked,))
        send, pending = hindsight.Hindsight.save, [blocked]

        def save(server, bank, item):
            send(server, bank, item)
            if item["document_id"].endswith(first) and pending:
                with connect_closing(board="ops") as conn:
                    kb.unblock_task(conn, pending.pop())
                self.complete(blocked)

        with mock.patch.object(hindsight.Hindsight, "save", save):
            self.complete(self.card())
        sent = [i["content"] for c in self.server.saves() for i in c["body"]["items"] if i["document_id"].endswith(blocked)]
        self.assertIn("Outcome: completed", sent[-1])


class MissedCardTests(RecordCase):
    """What the next save on a board picks up."""

    def missed_block(self):
        task_id = self.card()
        self.deliver = False
        self.block(task_id)
        self.deliver = True
        with connect_closing(board="ops") as conn, kb.write_txn(conn):
            conn.execute("UPDATE task_events SET created_at = created_at - 300 WHERE task_id = ?", (task_id,))
        return task_id

    def test_a_blocked_card_is_picked_up_once(self):
        blocked = self.missed_block()
        first, second = self.card(), self.card()
        self.complete(first)
        self.complete(second)
        self.assertEqual(self.saved_ids(), [first, blocked, second])

    def test_a_board_that_cannot_be_read_does_not_undo_the_save(self):
        task_id = self.card()
        with mock.patch.object(hermes_host, "cards", side_effect=hermes_host.HermesError("down")), self.assertNoLogs(LOGGER, "WARNING"):
            self.complete(task_id)
        self.assertEqual([r["task_id"] for r in self.receipts()], [task_id])


class SyncTests(RecordCase):
    def sync(self, *argv):
        return self.ctx.cli("sync", *argv)

    def test_sends_only_missing_cards_and_then_nothing(self):
        self.complete(self.card())
        missed = self.missed()
        self.server.calls.clear()
        self.assertEqual(self.sync()[0], 0)
        self.assertEqual(self.saved_ids(), [missed])
        self.assertIn("Replaced the seal.", self.server.saves()[0]["body"]["items"][0]["content"])
        self.server.calls.clear()
        self.assertEqual(self.sync("--all")[0], 0)
        self.assertEqual(self.saved_ids(), [])

    def test_ignores_cards_finished_before_the_mapping_unless_all(self):
        old = self.missed(finished_ago=3600)
        self.write_mapping({"ops": {"bank": "ops bank/1", "mapped_at": int(time.time()) - 60}})
        self.sync()
        self.assertEqual(self.saved_ids(), [])
        self.sync("--all")
        self.assertEqual(self.saved_ids(), [old])

    def test_blocked_card_whose_save_failed_is_caught_up(self):
        task_id = self.card()
        self.server.mode = "error"
        with self.assertLogs(LOGGER, "WARNING"):
            self.block(task_id)
        self.server.mode = "ok"
        self.server.calls.clear()
        self.sync()
        self.assertEqual(self.saved_ids(), [task_id])
        self.assertIn("Reason:\nNeed a part.", self.server.saves()[0]["body"]["items"][0]["content"])

    def fail_to_block(self, task_id, reason=None):
        self.server.mode = "error"
        with self.assertLogs(LOGGER, "WARNING"):
            self.block(task_id, reason=reason)
        self.server.mode = "ok"
        self.server.calls.clear()

    def test_card_blocked_without_a_reason_is_caught_up(self):
        task_id = self.card()
        self.fail_to_block(task_id)
        self.sync()
        self.assertEqual(self.saved_ids(), [task_id])
        self.server.calls.clear()
        self.sync("--all")
        self.assertEqual(self.saved_ids(), [])

    def test_a_second_block_does_not_bring_back_the_first_reason(self):
        task_id = self.card()
        self.block(task_id, reason="old reason")
        with connect_closing(board="ops") as conn:
            kb.unblock_task(conn, task_id)
        self.fail_to_block(task_id)
        self.sync()
        [call] = self.server.saves()
        self.assertNotIn("old reason", call["body"]["items"][0]["content"])

    def assert_sync_saves_the_block(self, task_id, reason):
        self.server.mode = "ok"
        self.server.calls.clear()
        self.sync()
        [call] = self.server.saves()
        content = call["body"]["items"][0]["content"]
        self.assertIn(f"Card: {task_id}\nOutcome: blocked", content)
        self.assertIn(f"Reason:\n{reason}", content)

    def test_repeated_block_that_hermes_sends_to_triage_is_caught_up(self):
        task_id = self.card()
        with connect_closing(board="ops") as conn:
            kb.block_task(conn, task_id, reason="first", kind="needs_input")
            kb.unblock_task(conn, task_id)
            self.server.mode = "error"
            with self.assertLogs(LOGGER, "WARNING"):
                kb.block_task(conn, task_id, reason="second", kind="needs_input")
        self.assertEqual(self.status(task_id), "triage")
        self.assert_sync_saves_the_block(task_id, "second")

    def test_card_waiting_on_another_card_is_caught_up(self):
        task_id, parent = self.card(), self.card()
        with connect_closing(board="ops") as conn:
            run_id = kb.claim_task(conn, task_id).current_run_id
            kb.link_tasks(conn, parent, task_id, expected_child_run_id=run_id)
            self.server.mode = "error"
            with self.assertLogs(LOGGER, "WARNING"):
                kb.block_task(conn, task_id, reason="after the other card", kind="dependency")
        self.assertEqual(self.status(task_id), "todo")
        self.assert_sync_saves_the_block(task_id, "after the other card")

    def test_card_that_only_got_a_parent_is_not_reported_as_blocked(self):
        linked, parent = self.card(), self.card()
        with connect_closing(board="ops") as conn:
            self.assertTrue(kb.link_tasks(conn, parent, linked))
            created = kb.create_task(conn, title="Later", assignee="alice", parents=[parent])
        self.assertEqual([self.status(linked), self.status(created)], ["todo", "todo"])
        self.sync("--all")
        self.assertEqual(self.saved_ids(), [])

    def test_card_parked_by_hermes_is_not_reported_as_its_earlier_block(self):
        task_id = self.card()
        self.fail_to_block(task_id, reason="old reason")
        with connect_closing(board="ops") as conn:
            kb.unblock_task(conn, task_id)
            with kb.write_txn(conn):
                conn.execute("UPDATE tasks SET status = 'blocked', block_kind = NULL WHERE id = ?", (task_id,))
        self.server.calls.clear()
        self.sync("--all")
        self.assertEqual(self.saved_ids(), [])

    def test_falling_back_to_the_default_bank_resends_nothing_unless_all(self):
        self.complete(self.card())
        self.write_mapping({}, default={"bank": "fallback", "mapped_at": 1})
        self.server.calls.clear()
        self.sync()
        self.assertEqual(self.server.saves(), [])
        self.sync("--all")
        self.assertEqual([c["bank"] for c in self.server.saves()], ["fallback"])

    def test_open_cards_are_not_sent(self):
        self.card()
        self.sync("--all")
        self.assertEqual(self.saved_ids(), [])

    def test_archived_finished_card_is_sent(self):
        task_id = self.missed()
        with connect_closing(board="ops") as conn:
            kb.archive_task(conn, task_id)
        self.sync()
        self.assertEqual(self.saved_ids(), [task_id])

    def test_dry_run_lists_and_sends_nothing(self):
        task_id = self.missed()
        code, out = self.sync("--dry-run")
        self.assertEqual(code, 0)
        self.assertIn(task_id, out)
        self.assertEqual((self.server.saves(), self.receipts()), ([], []))

    def test_board_filter(self):
        self.write_mapping({b: {"bank": b, "mapped_at": 1} for b in ("ops", "free")})
        self.missed()
        wanted = self.missed(board="free")
        self.sync("--board", " Free")
        self.assertEqual(self.saved_ids(), [wanted])

    def test_unmapped_board_is_an_error(self):
        self.assertEqual(self.sync("--board", "free")[0], 1)

    def test_default_covers_every_unmapped_board(self):
        self.write_mapping({}, default={"bank": "fallback", "mapped_at": 1})
        self.missed()
        self.missed(board="free")
        self.sync()
        self.assertEqual([c["bank"] for c in self.server.saves()], ["fallback", "fallback"])

    def test_down_server_stops_early_and_fails(self):
        for _ in range(5):
            self.missed()
        self.server.mode = "error"
        with self.assertLogs(LOGGER, "WARNING"):
            self.assertEqual(self.sync()[0], 1)
        self.assertEqual(len(self.server.saves()), 3)

    def test_what_a_worker_s_agent_runs_reads_and_sends_nothing(self):
        # It inherits the worker's database under every board's name, so another board would get this board's cards.
        self.write_mapping({b: {"bank": b, "mapped_at": 1} for b in ("ops", "free")})
        self.missed()
        os.environ.update(HERMES_KANBAN_BOARD="ops", HERMES_KANBAN_DB=str(kb.kanban_db_path(board="ops")))
        for command in ("sync", "check"):
            code, text = self.ctx.cli(command)
            self.assertEqual(code, 1)
            self.assertIn("while working a card", text)
        self.assertEqual(self.server.calls, [])


if __name__ == "__main__":
    unittest.main()
