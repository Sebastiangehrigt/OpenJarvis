"""Standard-library tests; no dependencies, credentials or external services."""

import unittest
from unittest.mock import patch

from openjarvis.channels import personal_team as team


def send(text, *, allowed=True, enabled=True):
    return team.handle_team_command(text, allowed=allowed, enabled=enabled)


class PersonalTeamTests(unittest.TestCase):
    def test_unrelated_messages_are_unchanged(self):
        for text in ("Jarvis", "/aufgabe morgen 7:30 Test", "/teams", "team plan"):
            with self.subTest(text=text):
                self.assertIsNone(send(text))

    def test_fail_closed_even_when_enabled(self):
        self.assertEqual(send("/team plan a", allowed=False), "")
        self.assertEqual(send("/team", allowed=False, enabled=False), "")

    def test_default_off(self):
        self.assertIn("nicht freigegeben", send("/team", enabled=False))

    def test_commands_and_bot_suffix(self):
        self.assertIn("/team plan", send("/team@MyBot"))
        self.assertIn("bereit", send(" /TEAM status "))
        self.assertIn("Unbekannter", send("/team shell ls"))

    def test_task_sort_is_stable_and_preserves_duplicates(self):
        reply = send("/team plan B; !hoch A; B; !niedrig C; !hoch D")
        self.assertIn(
            "1. [Hoch] A\n2. [Hoch] D\n3. [Normal] B\n"
            "4. [Normal] B\n5. [Niedrig] C",
            reply,
        )
        self.assertIn("Aufgaben → Sortierung", reply)
        self.assertIn("Aufgaben → Prüfung", reply)
        self.assertIn("Agenten (4)", reply)

    def test_budget_exact_cents_and_negative_balance(self):
        self.assertIn("Verbleibend: 0,00 €", send("/team budget 0,30; 0,1; 0,20"))
        self.assertIn("Verbleibend: -10,50 €", send("/team budget 0; 10,50"))

    def test_budget_rejects_bad_inputs(self):
        for value in ("NaN", "-1", "1e10", "0,001", "1.000,00", "1€", "1000000000"):
            with self.subTest(value=value):
                self.assertIn("Nur positive", send(f"/team budget 10; {value}"))
        self.assertIn("mindestens", send("/team budget 10"))

    def test_content_is_template_and_topic_is_used(self):
        reply = send("/team content Supermarkt-Tipps")
        self.assertIn("Vorlage", reply)
        self.assertIn("Supermarkt-Tipps", reply)
        self.assertIn("Content → Redaktion", reply)
        self.assertIn("Content → Prüfung", reply)

    def test_input_limits(self):
        self.assertIn("maximal", send("/team content " + "x" * 1500))
        self.assertIn("kurze Einträge", send("/team plan " + ";".join("x" * 9)))
        self.assertIn("Aufgabe stehen", send("/team plan !hoch"))
        self.assertIn("kurze Einträge", send("/team plan a;;b"))

    def test_parent_policy_and_duplicate_limit(self):
        run = team.AgentRun()
        root = run.workers[0]
        specialist = run.spawn(root, "Aufgaben")
        helper = run.spawn(specialist, "Sortierung")
        for parent, role in (
            (root, "Rechner"), (helper, "Prüfung"),
            (specialist, "Sortierung"), (specialist, "Budget"),
        ):
            with self.subTest(role=role), self.assertRaises(RuntimeError):
                run.spawn(parent, role)

    def test_global_limit(self):
        run = team.AgentRun()
        root = run.workers[0]
        for role in ("Aufgaben", "Budget", "Content"):
            run.spawn(root, role)
        run.spawn(run.workers[1], "Sortierung")
        run.spawn(run.workers[1], "Prüfung")
        self.assertEqual(len(run.workers), team.MAX_AGENTS)
        with self.assertRaises(RuntimeError):
            run.spawn(run.workers[2], "Rechner")

    def test_delegated_function_executes_in_child_context(self):
        run = team.AgentRun()
        root = run.workers[0]
        result = run.delegate(root, "Budget", lambda r, w: (w.id, w.role, w.parent))
        self.assertEqual(result, (2, "Budget", 1))

    def test_quality_gate_rejects_corrupted_results(self):
        with patch.object(team, "_calculate", return_value=(1, 123)):
            self.assertIn("abgebrochen", send("/team budget 100; 20"))
        with patch.object(team, "_sort_tasks", return_value=[]):
            self.assertIn("abgebrochen", send("/team plan important"))
        with patch.object(team, "_draft_content", return_value=[]):
            self.assertIn("abgebrochen", send("/team content test"))

    def test_no_persistence_between_calls(self):
        first = send("/team plan a")
        second = send("/team plan b")
        self.assertEqual(first.split("Agenten")[1], second.split("Agenten")[1])
        self.assertNotIn("[Normal] a", second)


class TelegramTeamTests(unittest.IsolatedAsyncioTestCase):
    def make_message(self, chat_id=123, chat_type="private"):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        return SimpleNamespace(
            chat=SimpleNamespace(id=chat_id, type=chat_type),
            reply_text=AsyncMock(),
        )

    async def test_unrelated_passes_to_existing_handler(self):
        message = self.make_message()
        self.assertFalse(await team.intercept_telegram_team(
            message, "/aufgaben", allowed_chat_ids=frozenset({"123"}), enabled=True
        ))
        message.reply_text.assert_not_called()

    async def test_allowed_reply_plain_and_silent(self):
        message = self.make_message()
        self.assertTrue(await team.intercept_telegram_team(
            message, "/team plan *test_", allowed_chat_ids=frozenset({"123"}),
            enabled=True,
        ))
        message.reply_text.assert_awaited_once()
        self.assertIn("*test_", message.reply_text.call_args.args[0])
        self.assertEqual(
            message.reply_text.call_args.kwargs,
            {"parse_mode": None, "disable_notification": True},
        )

    async def test_empty_allowlist_and_group_fail_closed(self):
        for message, allow in (
            (self.make_message(), frozenset()),
            (self.make_message(chat_type="group"), frozenset({"123"})),
            (self.make_message(), frozenset({"999"})),
        ):
            self.assertTrue(await team.intercept_telegram_team(
                message, "/team", allowed_chat_ids=allow, enabled=True
            ))
            message.reply_text.assert_not_called()

    async def test_delivery_failure_never_falls_through(self):
        message = self.make_message()
        message.reply_text.side_effect = OSError("private")
        with self.assertLogs(team.logger, level="WARNING") as logs:
            self.assertTrue(await team.intercept_telegram_team(
                message, "/team", allowed_chat_ids=frozenset({"123"}), enabled=True
            ))
        self.assertNotIn("private", str(logs.output))


if __name__ == "__main__":
    unittest.main()
