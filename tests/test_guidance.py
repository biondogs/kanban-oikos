import os
import re
import unittest

from support import LOGGER, HermesCase
from test_commands import CommandCase

TOOL = "kanban_suggest_guidance"
SKILL_TOOL = "kanban_board_skill"


def skill(name, description="How to deploy.", body="Use the blue lane."):
    return f"---\nname: {name}\ndescription: {description}\n---\n\n{body}\n"


class GuidanceCase(HermesCase):
    def board_file(self, board, path, text):
        file = self.shared / "boards" / board / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
        return file

    def worker(self, board="ops", task="t_1"):
        os.environ.update(HERMES_KANBAN_TASK=task, HERMES_KANBAN_BOARD=board)
        return self.register()

    def first_turn(self, ctx):
        return (ctx.fire("pre_llm_call") or {}).get("context", "")

    def offered(self, ctx):
        """The skills that the worker's instructions list."""
        return re.findall(r"^- ([\w-]+): ", ctx.instructions(), re.MULTILINE)


class RulesTests(GuidanceCase):
    def test_worker_gets_the_rules_of_its_board_only(self):
        self.board_file("ops", "rules.md", "Never restart pump 7.")
        self.board_file("free", "rules.md", "Ask Ana first.")
        text = self.worker("ops").instructions()
        self.assertIn("Never restart pump 7.", text)
        self.assertIn("'ops'", text)
        self.assertNotIn("Ana", text)

    def test_nothing_outside_a_worker_or_without_rules(self):
        self.board_file("ops", "rules.md", "Never restart pump 7.")
        self.board_file("empty", "rules.md", " \n")
        os.environ["HERMES_KANBAN_BOARD"] = "ops"
        self.assertEqual(self.register().instructions(), "")
        self.assertEqual(self.worker("free").instructions(), "")
        self.assertEqual(self.worker("empty").instructions(), "")

    def test_rules_edited_by_hand_beyond_the_limit_are_cut_with_a_warning(self):
        path = self.board_file("ops", "rules.md", "First rule.\n" + "x" * 9_000)
        with self.assertLogs(LOGGER, "WARNING") as logs:
            text = self.worker("ops").instructions()
        self.assertEqual(len(logs.records), 1)
        self.assertIn("First rule.", text)
        self.assertIn(str(path), text)

    def test_unreadable_rules_do_not_stop_the_worker(self):
        self.board_file("ops", "rules.md", "").write_bytes(b"\xff\xfe\x00")
        self.board_file("ops", "skills/deploy/SKILL.md", skill("deploy"))
        with self.assertLogs(LOGGER, "WARNING"):
            ctx = self.worker("ops")
        self.assertNotIn("Rules", ctx.instructions())
        self.assertEqual(self.offered(ctx), ["deploy"])


class SkillTests(GuidanceCase):
    def test_description_in_every_form_that_front_matter_has(self):
        for text in ("Paint a door.", '"Paint a door."', "'Paint a door.'", ">\n  Paint\n  a door.", "|-\n  Paint a\n  door.",
                     "Paint\n  a door.", ">-\n  Paint a door.\nlicense: MIT"):
            with self.subTest(text):
                self.board_file("ops", "skills/paint/SKILL.md", f"---\nname: paint\ndescription: {text}\n---\n\ndescription: not this\n")
                self.assertIn("- paint: Paint a door.\n", self.worker("ops").instructions() + "\n")

    def test_worker_is_offered_the_skills_of_its_board_only(self):
        path = self.board_file("ops", "skills/deploy/SKILL.md", skill("deploy"))
        self.board_file("free", "skills/greet/SKILL.md", skill("greet"))
        ctx = self.worker("ops")
        self.assertEqual(self.offered(ctx), ["deploy"])
        self.assertIn("- deploy: How to deploy.", ctx.instructions())
        self.assertIn(SKILL_TOOL, ctx.instructions())
        self.assertEqual(ctx.tool(SKILL_TOOL, name="deploy"),
                         {"name": "deploy", "content": path.read_text(), "folder": str(path.parent)})
        for name in ("greet", "../../free/skills/greet"):
            self.assertIn("error", ctx.tool(SKILL_TOOL, name=name))
        self.assertEqual(self.first_turn(ctx), "")

    def test_nothing_outside_a_worker(self):
        self.board_file("ops", "skills/deploy/SKILL.md", skill("deploy"))
        self.board_file("ops", "skills.json", '{"always": ["deploy"]}')
        os.environ["HERMES_KANBAN_BOARD"] = "ops"
        ctx = self.register()
        self.assertEqual((ctx.instructions(), self.first_turn(ctx)), ("", ""))
        self.assertFalse(ctx.is_tool_available(SKILL_TOOL))
        self.assertIn("error", ctx.tool(SKILL_TOOL, name="deploy"))

    def test_always_on_skill_is_in_every_turn_in_full(self):
        self.board_file("ops", "skills/deploy/SKILL.md", skill("deploy"))
        self.board_file("ops", "skills/greet/SKILL.md", skill("greet", body="Say hello."))
        self.board_file("ops", "skills.json", '{"always": ["deploy"]}')
        ctx = self.worker("ops")
        self.assertEqual(self.offered(ctx), ["deploy", "greet"])
        for _ in range(2):
            self.assertIn("Use the blue lane.", self.first_turn(ctx))
            self.assertNotIn("Say hello.", self.first_turn(ctx))

    def test_broken_skills_are_skipped_with_one_warning_each(self):
        self.board_file("ops", "skills/good/SKILL.md", skill("good"))
        self.board_file("ops", "skills/plain/SKILL.md", "no front matter")
        self.board_file("ops", "skills/bad name/SKILL.md", skill("bad"))
        self.board_file("ops", "skills/bytes/SKILL.md", "").write_bytes(b"\xff\xfe\x00")
        (self.shared / "boards/ops/skills/empty").mkdir()
        with self.assertLogs(LOGGER, "WARNING") as logs:
            ctx = self.worker("ops")
        self.assertEqual(self.offered(ctx), ["good"])
        self.assertEqual(len(logs.records), 4)

    def test_always_on_skills_beyond_the_limit_are_offered_only(self):
        self.board_file("ops", "skills/a/SKILL.md", skill("a", body="short"))
        self.board_file("ops", "skills/b/SKILL.md", skill("b", body="y" * 9_000))
        self.board_file("ops", "skills.json", '{"always": ["a", "b"]}')
        with self.assertLogs(LOGGER, "WARNING"):
            ctx = self.worker("ops")
        text = self.first_turn(ctx)
        self.assertIn("short", text)
        self.assertNotIn("yyy", text)
        self.assertEqual(self.offered(ctx), ["a", "b"])


class SuggestionTests(CommandCase, GuidanceCase):
    def suggest(self, **params):
        os.environ.update(HERMES_KANBAN_TASK="t_1", HERMES_KANBAN_BOARD="ops")
        answer = self.ctx.tool(TOOL, **params)
        del os.environ["HERMES_KANBAN_TASK"], os.environ["HERMES_KANBAN_BOARD"]
        return answer

    def rules(self):
        file = self.shared / "boards/ops/rules.md"
        return file.read_text() if file.exists() else ""

    def waiting(self):
        return sorted(p.stem for p in self.shared.glob("boards/*/suggestions/*.json"))

    def test_tool_is_offered_to_workers_only(self):
        self.assertFalse(self.ctx.is_tool_available(TOOL))
        os.environ["HERMES_KANBAN_TASK"] = "t_1"
        self.assertTrue(self.ctx.is_tool_available(TOOL))
        del os.environ["HERMES_KANBAN_TASK"]
        self.assertIn("error", self.ctx.tool(TOOL, kind="rule", text="x"))
        self.assertEqual(self.waiting(), [])

    def test_suggested_rule_counts_only_after_approval(self):
        self.board_file("ops", "rules.md", "Old rule.")
        answer = self.suggest(kind="rule", text="Check the valve first.", reason="It leaked twice.")
        self.assertEqual(self.waiting(), [answer["id"]])
        self.assertEqual(self.rules(), "Old rule.")
        listed = self.run_cli("suggestions")[1]
        for part in (answer["id"], "ops", "t_1", "Check the valve first.", "It leaked twice."):
            self.assertIn(part, listed)
        self.assertEqual(self.run_cli("approve", answer["id"])[0], 0)
        self.assertIn("Old rule.", self.rules())
        self.assertIn("Check the valve first.", self.rules())
        self.assertEqual(self.waiting(), [])

    def test_rejected_suggestion_is_gone(self):
        answer = self.suggest(kind="rule", text="Skip the tests.")
        self.assertEqual(self.run_cli("reject", answer["id"])[0], 0)
        self.assertEqual((self.waiting(), self.rules()), ([], ""))
        self.assertEqual(self.run_cli("approve", answer["id"])[0], 1)

    def test_suggested_skill_is_added_and_never_replaces_silently(self):
        first = self.suggest(kind="skill", name="deploy", text=skill("deploy"))
        self.assertEqual(self.run_cli("approve", first["id"])[0], 0)
        second = self.suggest(kind="skill", name="deploy", text=skill("deploy", body="Use the red lane."))
        self.assertEqual(self.run_cli("approve", second["id"])[0], 1)
        self.assertEqual(self.waiting(), [second["id"]])
        self.assertEqual(self.run_cli("approve", second["id"], "--replace")[0], 0)
        self.assertIn("red lane", (self.shared / "boards/ops/skills/deploy/SKILL.md").read_text())

    def test_unusable_suggestions_are_refused(self):
        for params in ({}, {"kind": "rule", "text": " "}, {"kind": "rule", "text": "x" * 5_000}, {"kind": "other", "text": "x"},
                       {"kind": "skill", "text": skill("a")}, {"kind": "skill", "name": "../a", "text": skill("a")},
                       {"kind": "skill", "name": "a", "text": "no front matter"}, {"kind": "rule", "text": 7}):
            with self.subTest(params=str(params)[:60]):
                self.assertIn("error", self.suggest(**params))
        self.assertEqual(self.waiting(), [])

    def test_secrets_are_redacted_and_the_queue_is_bounded(self):
        secret = "ghp_" + "a1B2" * 9
        self.suggest(kind="rule", text=f"Use {secret}.")
        self.assertNotIn(secret, self.run_cli("suggestions")[1])
        for i in range(30):
            answer = self.suggest(kind="rule", text=f"Rule {i}.")
        self.assertIn("error", answer)
        self.assertEqual(len(self.waiting()), 20)

    def test_approval_that_would_exceed_the_limit_changes_nothing(self):
        self.board_file("ops", "rules.md", "x" * 3_700)
        answer = self.suggest(kind="rule", text="y" * 500)
        self.assertEqual(self.run_cli("approve", answer["id"])[0], 1)
        self.assertEqual((self.rules(), self.waiting()), ("x" * 3_700, [answer["id"]]))


class GuidanceCommandTests(CommandCase, GuidanceCase):
    def source(self, name="deploy", text=None):
        folder = self.root.parent / "src" / name
        (folder / "references").mkdir(parents=True)
        (folder / "SKILL.md").write_text(text or skill(name))
        (folder / "references" / "more.md").write_text("details")
        return str(folder)

    def test_rules_set_show_and_clear(self):
        file = self.root.parent / "r.md"
        file.write_text("Be brief.\n")
        self.assertEqual(self.run_cli("rules", " Ops", "--from", str(file))[0], 0)
        self.assertEqual(self.run_cli("rules", "ops"), (0, "Be brief.\n"))
        self.assertEqual(self.run_cli("rules", "ops", "--clear")[0], 0)
        self.assertIn("no rules", self.run_cli("rules", "ops")[1])

    def test_rules_are_either_set_or_cleared(self):
        self.board_file("ops", "rules.md", "Old rule.")
        file = self.root.parent / "r.md"
        file.write_text("New rule.")
        self.assertEqual(self.run_cli("rules", "ops", "--from", str(file), "--clear")[0], 1)
        self.assertEqual(self.run_cli("rules", "ops")[1], "Old rule.\n")

    def test_unusable_rules_are_refused_and_the_old_ones_stay(self):
        self.board_file("ops", "rules.md", "Old rule.")
        for data in (b"x" * 5_000, b" ", b"\xff\xfe\x00"):
            file = self.root.parent / "r.md"
            file.write_bytes(data)
            self.assertEqual(self.run_cli("rules", "ops", "--from", str(file))[0], 1)
        self.assertEqual(self.run_cli("rules", "ops", "--from", str(self.root / "absent"))[0], 1)
        self.assertEqual(self.run_cli("rules", "ops")[1], "Old rule.\n")

    def test_skill_is_added_listed_switched_and_removed(self):
        self.assertEqual(self.run_cli("add-skill", "ops", self.source(), "--always")[0], 0)
        self.assertTrue((self.shared / "boards/ops/skills/deploy/references/more.md").exists())
        self.assertRegex(self.run_cli("skills", "ops")[1], r"deploy +always +How to deploy\.")
        self.assertEqual(self.run_cli("set-skill", "ops", "deploy", "offered")[0], 0)
        self.assertRegex(self.run_cli("skills", "ops")[1], r"deploy +offered")
        self.assertEqual(self.run_cli("set-skill", "ops", "absent", "always")[0], 1)
        self.run_cli("set-skill", "ops", "deploy", "always")
        self.assertEqual(self.run_cli("remove-skill", "ops", "deploy")[0], 0)
        self.assertFalse((self.shared / "boards/ops/skills/deploy").exists())
        self.board_file("ops", "skills/deploy/SKILL.md", "---\ndescription: Another skill.\n---\n")
        self.assertRegex(self.run_cli("skills", "ops")[1], r"deploy +offered +Another skill\.")
        self.run_cli("remove-skill", "ops", "deploy")
        self.assertEqual(self.run_cli("remove-skill", "ops", "../skills")[0], 1)

    def test_folder_without_a_usable_skill_is_refused(self):
        self.assertEqual(self.run_cli("add-skill", "ops", self.source(text="no front matter"))[0], 1)
        self.assertEqual(self.run_cli("add-skill", "ops", str(self.root / "absent"))[0], 1)
        self.assertIn("no skills", self.run_cli("skills", "ops")[1])

    def test_neither_a_worker_nor_what_it_runs_can_change_anything(self):
        self.board_file("ops", "rules.md", "Old rule.")
        source = self.source()
        for mark in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_WORKSPACE"):
            os.environ[mark] = "x"
            for argv in (("rules", "ops", "--clear"), ("add-skill", "ops", source), ("approve", "x"), ("reject", "x"),
                         ("remove-skill", "ops", "deploy"), ("set-skill", "ops", "deploy", "always")):
                code, text = self.run_cli(*argv)
                self.assertEqual(code, 1, argv)
                self.assertIn(TOOL, text)
            del os.environ[mark]
        self.assertEqual(self.run_cli("rules", "ops")[1], "Old rule.\n")

    def test_check_covers_a_board_that_has_only_guidance(self):
        self.board_file("free", "rules.md", "Be brief.")
        self.board_file("free", "skills/deploy/SKILL.md", skill("deploy"))
        code, text = self.run_cli("check")
        self.assertEqual(code, 0, text)
        self.assertRegex(text, r"free.*\n +ok +rules \(9 characters\), 1 skill")

    def test_check_finds_broken_guidance_and_a_missing_board(self):
        self.board_file("free", "rules.md", "x" * 5_000)
        self.board_file("free", "skills/plain/SKILL.md", "no front matter")
        self.board_file("free", "skills.json", '{"always": ["gone"]}')
        self.board_file("typo", "rules.md", "Be brief.")
        code, text = self.run_cli("check")
        self.assertEqual(code, 1)
        self.assertEqual(len([line for line in text.splitlines() if "MISSING" in line]), 4, text)


if __name__ == "__main__":
    unittest.main()
